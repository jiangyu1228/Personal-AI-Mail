import type { SyncRunItem } from "./api-client.ts";

export type WorkspaceEvent =
  | {
      type: "mail.synced";
      data: { account_id: string; run_id: string; saved_count: number; timestamp: string };
    }
  | {
      type: "ai.analyzed";
      data: {
        message_id: string;
        status: "completed" | "blocked_by_rule" | "failed";
        category: string | null;
        timestamp: string;
      };
    }
  | {
      type: "sync.status";
      data: {
        account_id: string;
        run_id: string;
        status: "running" | "completed" | "failed";
        progress: SyncRunItem["progress"];
        timestamp: string;
      };
    };

export interface WorkspaceEventSubscriptionOptions {
  signal: AbortSignal;
  onEvent: (event: WorkspaceEvent) => void;
  onOpen?: () => void;
}

const RECONNECT_DELAYS_MS = [1000, 2000, 5000, 10000, 20000, 30000];
const HEALTHY_CONNECTION_MS = 30_000;
const READ_IDLE_TIMEOUT_MS = 60_000;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.length > 0;
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

/** 校验可选的同步计数并提取协议约定的字段。 */
function parseProgress(value: unknown): SyncRunItem["progress"] | undefined {
  if (!isRecord(value)) return;
  const progress: SyncRunItem["progress"] = {};
  for (const key of ["total", "processed", "saved"] as const) {
    const count = value[key];
    if (count === undefined) continue;
    if (!isCount(count)) return;
    progress[key] = count;
  }
  return progress;
}

/** 忽略无法解析或不符合契约的帧，仅向页面交付约定的元数据。 */
function parseWorkspaceEvent(type: string, data: string): WorkspaceEvent | undefined {
  if (type !== "mail.synced" && type !== "ai.analyzed" && type !== "sync.status") return;

  let payload: unknown;
  try {
    payload = JSON.parse(data);
  } catch {
    return;
  }
  if (!isRecord(payload) || !isNonEmptyString(payload.timestamp)) return;

  const { account_id, run_id, message_id, status, saved_count, category, timestamp } = payload;
  if (type === "ai.analyzed") {
    if (
      isNonEmptyString(message_id) &&
      (status === "completed" || status === "blocked_by_rule" || status === "failed") &&
      (typeof category === "string" || category === null)
    ) {
      return { type, data: { message_id, status, category, timestamp } };
    }
    return;
  }

  if (!isNonEmptyString(account_id) || !isNonEmptyString(run_id)) return;
  if (type === "mail.synced") {
    if (isCount(saved_count)) return { type, data: { account_id, run_id, saved_count, timestamp } };
    return;
  }

  if (status !== "running" && status !== "completed" && status !== "failed") return;
  const progress = parseProgress(payload.progress);
  if (progress) return { type, data: { account_id, run_id, status, progress, timestamp } };
}

/** 逐行读取单次连接，断开时丢弃未收齐的帧并释放读锁。 */
async function readWorkspaceEventStream(
  body: ReadableStream<Uint8Array>,
  { signal, onOpen, onEvent }: WorkspaceEventSubscriptionOptions
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let partialLine = "";
  let previousChunkEndedWithCR = false;
  let eventType = "";
  let dataLines: string[] = [];

  /** 空行结束当前帧，注释和其他 SSE 控制字段无需交付给页面。 */
  function consumeLine(line: string): void {
    if (line === "") {
      const event = dataLines.length > 0 && parseWorkspaceEvent(eventType, dataLines.join("\n"));
      eventType = "";
      dataLines = [];
      if (event) onEvent(event);
      return;
    }

    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    if (field !== "event" && field !== "data") return;

    let value = colon < 0 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") eventType = value;
    else dataLines.push(value);
  }

  /** CR 已结束上一行，若后续块以 LF 开头则跳过，以免多断出一个空行。 */
  function consumeText(decoded: string): void {
    if (decoded === "") return;
    const text = previousChunkEndedWithCR && decoded.startsWith("\n")
      ? decoded.slice(1)
      : decoded;
    previousChunkEndedWithCR = text.endsWith("\r");

    let offset = 0;
    for (const lineEnd of text.matchAll(/\r\n?|\n/g)) {
      if (signal.aborted) return;
      const line = partialLine + text.slice(offset, lineEnd.index);
      partialLine = "";
      offset = lineEnd.index + lineEnd[0].length;
      consumeLine(line);
    }
    partialLine += text.slice(offset);
  }

  const cancelReader = () => {
    void reader.cancel().catch(() => undefined);
  };
  signal.addEventListener("abort", cancelReader, { once: true });

  try {
    onOpen?.();
    while (!signal.aborted) {
      let chunk: ReadableStreamReadResult<Uint8Array>;
      const idleTimer = setTimeout(cancelReader, READ_IDLE_TIMEOUT_MS);
      try {
        chunk = await reader.read();
      } catch {
        return;
      } finally {
        clearTimeout(idleTimer);
      }
      if (signal.aborted || chunk.done) return;
      consumeText(decoder.decode(chunk.value, { stream: true }));
    }
  } finally {
    signal.removeEventListener("abort", cancelReader);
    cancelReader();
    reader.releaseLock();
  }
}

/** 退避计时可立即取消，避免页面卸载后重新发起连接。 */
function waitForReconnect(delay: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, delay);
    signal.addEventListener("abort", finish, { once: true });
  });
}

/**
 * 使用调用方鉴权后的响应持续订阅，open 返回 null 时结束连接。
 * 连接稳定持续一段时间后才重置退避，防止代理反复关闭短连接。
 */
export async function subscribeToWorkspaceEventStream(
  open: (signal: AbortSignal) => Promise<Response | null>,
  options: WorkspaceEventSubscriptionOptions
): Promise<void> {
  const { signal } = options;
  let attempt = 0;

  while (!signal.aborted) {
    const response = await open(signal).catch(() => undefined);
    if (response === null) return;
    if (response) {
      const body = response.body;
      const contentType = response.headers.get("Content-Type")?.split(";", 1)[0].trim().toLowerCase();
      if (body && !signal.aborted && contentType === "text/event-stream") {
        const connectedAt = performance.now();
        await readWorkspaceEventStream(body, options);
        if (performance.now() - connectedAt >= HEALTHY_CONNECTION_MS) {
          attempt = 0;
        }
      } else {
        void body?.cancel().catch(() => undefined);
      }
    }

    if (signal.aborted) return;
    await waitForReconnect(RECONNECT_DELAYS_MS[attempt], signal);
    attempt = Math.min(attempt + 1, RECONNECT_DELAYS_MS.length - 1);
  }
}
