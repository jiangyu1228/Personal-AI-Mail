import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";

import { createApiClient, MemorySessionStore } from "../src/lib/api-client.ts";
import type { WorkspaceEvent } from "../src/lib/workspace-events.ts";

const timestamp = "2026-11-27T00:00:00Z";
const synced = { account_id: "acc-1", run_id: "run-1", saved_count: 2, timestamp };

/** 创建独立于 fetch 取消行为的本地流，用于直接观察读锁和取消。 */
function sseResponse(body: BodyInit): Response {
  return new Response(body, {
    headers: { "Content-Type": "text/event-stream; charset=utf-8" },
  });
}

/** 按后端格式组装一帧事件。 */
function frame(type: string, payload: object): string {
  return `event: ${type}\ndata: ${JSON.stringify(payload)}\n\n`;
}

test("SSE decodes split UTF-8 and CRLF, standalone CR, LF and multiline data", { timeout: 2000 }, async (t) => {
  const controller = new AbortController();
  t.after(() => controller.abort());
  const analyzed = { message_id: "msg-1", status: "completed", category: "工作", timestamp };
  const syncStatus = {
    account_id: "acc-1",
    run_id: "run-1",
    status: "running",
    progress: { total: 5, processed: 3, saved: 2 },
    timestamp,
  };
  const bytes = new TextEncoder().encode(
    "\uFEFF: connected\n\n: ping\r\n\r\n" +
    "event: mail.synced\rdata: {\"account_id\":\"acc-1\",\r" +
    ": ping\rdata: \"run_id\":\"run-1\",\"saved_count\":2,\r" +
    `data: "timestamp":"${timestamp}"}\r\r` +
    `event: ai.analyzed\r\ndata:${JSON.stringify(analyzed)}\r\n\r\n` +
    frame("sync.status", syncStatus)
  );
  const response = sseResponse(new ReadableStream<Uint8Array>({
    start(stream) {
      for (const byte of bytes) stream.enqueue(Uint8Array.of(byte));
    },
  }));
  const signals: (AbortSignal | null | undefined)[] = [];
  const client = createApiClient({
    fetchImpl: async (_input, init) => {
      signals.push(init?.signal);
      return response;
    },
  });
  const received: (WorkspaceEvent | "open")[] = [];

  await client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onOpen: () => received.push("open"),
    onEvent(event) {
      received.push(event);
      if (event.type === "sync.status") controller.abort();
    },
  });

  assert.deepEqual(received, [
    "open",
    { type: "mail.synced", data: synced },
    { type: "ai.analyzed", data: analyzed },
    { type: "sync.status", data: syncStatus },
  ]);
  assert.deepEqual(signals, [controller.signal]);
  assert.equal(response.body?.locked, false);
});

test("SSE ignores malformed frames and only forwards the contracted metadata", { timeout: 2000 }, async (t) => {
  const controller = new AbortController();
  t.after(() => controller.abort());
  const syncStatus = { account_id: "acc-1", run_id: "run-1", status: "failed", timestamp };
  const blocked = { message_id: "msg-1", status: "blocked_by_rule", category: null, timestamp };
  const response = sseResponse([
    frame("unrecognized", synced),
    "event: mail.synced\ndata: broken JSON\n\n",
    frame("mail.synced", { accountId: "acc-1", run_id: "run-1", saved_count: 1, timestamp }),
    frame("mail.synced", { ...synced, saved_count: "2" }),
    frame("mail.synced", { ...synced, saved_count: -1 }),
    frame("ai.analyzed", { ...blocked, status: "pending" }),
    frame("ai.analyzed", { ...blocked, category: false }),
    frame("sync.status", { ...syncStatus, progress: [] }),
    frame("sync.status", { ...syncStatus, progress: { total: "2" } }),
    `event: mail.synced\n\ndata: ${JSON.stringify(synced)}\n\n`,
    frame("sync.status", { ...syncStatus, progress: { saved: 0, unexpected: "extra" } }),
    frame("ai.analyzed", { ...blocked, subject: "excluded" }),
    frame("mail.synced", synced),
    frame("mail.synced", { ...synced, run_id: "after-abort" }),
  ].join(""));
  const client = createApiClient({ fetchImpl: async () => response });
  const received: WorkspaceEvent[] = [];

  await client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onEvent(event) {
      received.push(event);
      if (event.type === "mail.synced" && event.data.run_id === "run-1") controller.abort();
    },
  });

  assert.deepEqual(received, [
    { type: "sync.status", data: { ...syncStatus, progress: { saved: 0 } } },
    { type: "ai.analyzed", data: blocked },
    { type: "mail.synced", data: synced },
  ]);
});

test("SSE reopens after EOF, drops partial frames and calls onOpen on each connection", { timeout: 2000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const controller = new AbortController();
  t.after(() => controller.abort());
  const first = sseResponse(frame("mail.synced", { ...synced, run_id: "incomplete" }).slice(0, -1));
  const second = sseResponse(frame("mail.synced", synced));
  const openedAndReceived: (WorkspaceEvent | "open")[] = [];
  let connections = 0;
  const client = createApiClient({
    fetchImpl: async () => (++connections === 1 ? first : second),
  });

  const subscription = client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onOpen: () => openedAndReceived.push("open"),
    onEvent(event) {
      openedAndReceived.push(event);
      if (event.type === "mail.synced" && event.data.run_id === "run-1") controller.abort();
    },
  });

  await nextTurn();
  assert.deepEqual(openedAndReceived, ["open"]);
  assert.equal(first.body?.locked, false);
  t.mock.timers.tick(999);
  await nextTurn();
  assert.equal(connections, 1);
  t.mock.timers.tick(1);
  await subscription;
  assert.equal(connections, 2);
  assert.deepEqual(openedAndReceived, ["open", "open", { type: "mail.synced", data: synced }]);
});

test("SSE backs off at 1, 2, 5, 10, 20 and at most 30 seconds", { timeout: 2000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const controller = new AbortController();
  t.after(() => controller.abort());
  let attempts = 0;
  let opens = 0;
  const client = createApiClient({
    fetchImpl: async () => {
      attempts++;
      if (attempts % 2 === 0) return Response.json({ detail: "unavailable" }, { status: 503 });
      throw new TypeError("network disconnected");
    },
  });

  const subscription = client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onOpen: () => opens++,
    onEvent() {},
  });
  await nextTurn();
  assert.equal(attempts, 1);

  for (const [index, delay] of [1000, 2000, 5000, 10000, 20000, 30000, 30000].entries()) {
    t.mock.timers.tick(delay - 1);
    await nextTurn();
    assert.equal(attempts, index + 1);
    t.mock.timers.tick(1);
    await nextTurn();
    assert.equal(attempts, index + 2);
  }

  controller.abort();
  await subscription;
  t.mock.timers.tick(60000);
  await nextTurn();
  assert.equal(attempts, 8);
  assert.equal(opens, 0);
});

test("SSE increases retry delays when successful connections close right after the opening comment", { timeout: 2000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const controller = new AbortController();
  t.after(() => controller.abort());
  let opens = 0;
  const client = createApiClient({ fetchImpl: async () => sseResponse(": connected\n\n") });
  const subscription = client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onOpen: () => opens++,
    onEvent() {},
  });
  await nextTurn();
  assert.equal(opens, 1);

  for (const [index, delay] of [1000, 2000, 5000, 10000, 20000, 30000, 30000].entries()) {
    t.mock.timers.tick(delay - 1);
    await nextTurn();
    assert.equal(opens, index + 1);
    t.mock.timers.tick(1);
    await nextTurn();
    assert.equal(opens, index + 2);
  }

  controller.abort();
  await subscription;
});

test("SSE resets backoff only after a stream stays open for at least 30 seconds", { timeout: 2000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  t.mock.method(performance, "now", () => Date.now());
  const controller = new AbortController();
  t.after(() => controller.abort());
  const streams: ReadableStreamDefaultController<Uint8Array>[] = [];
  let attempts = 0;
  const client = createApiClient({
    fetchImpl: async () => {
      attempts++;
      if (attempts === 1) return sseResponse(": connected\n\n");
      return sseResponse(new ReadableStream<Uint8Array>({
        start(stream) {
          streams.push(stream);
          stream.enqueue(new TextEncoder().encode(": connected\n\n"));
        },
      }));
    },
  });
  const subscription = client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onEvent() {},
  });

  await nextTurn();
  t.mock.timers.tick(1000);
  await nextTurn();
  assert.equal(attempts, 2);
  t.mock.timers.tick(29999);
  streams[0].close();
  await nextTurn();
  t.mock.timers.tick(1999);
  await nextTurn();
  assert.equal(attempts, 2);
  t.mock.timers.tick(1);
  await nextTurn();
  assert.equal(attempts, 3);

  t.mock.timers.tick(30000);
  streams[1].close();
  await nextTurn();
  t.mock.timers.tick(999);
  await nextTurn();
  assert.equal(attempts, 3);
  t.mock.timers.tick(1);
  await nextTurn();
  assert.equal(attempts, 4);

  controller.abort();
  await subscription;
});

test("SSE abort releases an idle reader promptly even while underlying cancellation settles", { timeout: 2000 }, async (t) => {
  const controller = new AbortController();
  const cancellation = Promise.withResolvers<void>();
  t.after(() => {
    controller.abort();
    cancellation.resolve();
  });
  let cancellations = 0;
  const response = sseResponse(new ReadableStream<Uint8Array>({
    cancel() {
      cancellations++;
      return cancellation.promise;
    },
  }));
  const client = createApiClient({ fetchImpl: async () => response });
  const subscription = client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onEvent() {},
  });
  await nextTurn();
  assert.equal(response.body?.locked, true);

  controller.abort();
  await subscription;
  assert.equal(cancellations, 1);
  assert.equal(response.body?.locked, false);
});

test("SSE counts heartbeat bytes as activity and reconnects when the stream goes silent", { timeout: 2000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const controller = new AbortController();
  t.after(() => controller.abort());
  const encoder = new TextEncoder();
  let streamController!: ReadableStreamDefaultController<Uint8Array>;
  let cancelled = false;
  const first = sseResponse(new ReadableStream<Uint8Array>({
    start(stream) {
      streamController = stream;
      stream.enqueue(encoder.encode(": connected\n\n"));
    },
    cancel() {
      cancelled = true;
    },
  }));
  let connections = 0;
  const client = createApiClient({
    fetchImpl: async () => ++connections === 1 ? first : sseResponse(frame("mail.synced", synced)),
  });
  const subscription = client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onEvent: () => controller.abort(),
  });

  await nextTurn();
  t.mock.timers.tick(25_000);
  streamController.enqueue(encoder.encode(": ping\n\n"));
  await nextTurn();
  t.mock.timers.tick(59_999);
  await nextTurn();
  assert.equal(cancelled, false);
  t.mock.timers.tick(1);
  await nextTurn();
  assert.equal(cancelled, true);
  assert.equal(first.body?.locked, false);
  assert.equal(connections, 1);
  t.mock.timers.tick(1000);
  await subscription;
  assert.equal(connections, 2);
});

test("SSE does not fetch for an already aborted subscription", async () => {
  let attempts = 0;
  const client = createApiClient({
    fetchImpl: async () => {
      attempts++;
      return sseResponse("");
    },
  });
  await client.subscribeWorkspaceEvents({ signal: AbortSignal.abort(), onEvent() {} });
  assert.equal(attempts, 0);
});

test("SSE shares 401 refresh with JSON requests and sends tokens only in headers", { timeout: 2000 }, async (t) => {
  const controller = new AbortController();
  t.after(() => controller.abort());
  const refresh = Promise.withResolvers<Response>();
  const store = new MemorySessionStore({
    accessToken: "expired-access",
    refreshToken: "old-refresh",
    workspaceId: "ws-001",
  });
  const calls: { url: string; auth: string | null; workspace: string | null; accept: string | null }[] = [];
  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    sessionStore: store,
    fetchImpl: async (input, init) => {
      const url = String(input);
      const headers = new Headers(init?.headers);
      const auth = headers.get("Authorization");
      calls.push({ url, auth, workspace: headers.get("X-Workspace-Id"), accept: headers.get("Accept") });
      if (url.endsWith("/auth/refresh")) return refresh.promise;
      if (auth === "Bearer expired-access") return Response.json({}, { status: 401 });
      return url.endsWith("/events/stream") ? sseResponse(frame("mail.synced", synced)) : Response.json([]);
    },
  });
  const received: WorkspaceEvent[] = [];
  const subscription = client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onEvent(event) {
      received.push(event);
      controller.abort();
    },
  });
  const accounts = client.listAccounts();

  await nextTurn();
  refresh.resolve(Response.json({ access_token: "fresh-access", refresh_token: "fresh-refresh" }));
  assert.deepEqual(await accounts, []);
  await subscription;

  assert.equal(calls.filter(({ url }) => url.endsWith("/auth/refresh")).length, 1);
  const eventRequest = {
    url: "http://localhost:8000/events/stream",
    workspace: "ws-001",
    accept: "text/event-stream",
  };
  assert.deepEqual(calls.filter(({ url }) => url.includes("/events/stream")), [
    { ...eventRequest, auth: "Bearer expired-access" },
    { ...eventRequest, auth: "Bearer fresh-access" },
  ]);
  assert.deepEqual(received, [{ type: "mail.synced", data: synced }]);
});

test("SSE keeps the session and backs off after a temporary refresh failure", { timeout: 2000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const controller = new AbortController();
  t.after(() => controller.abort());
  const store = new MemorySessionStore({
    accessToken: "expired-access", refreshToken: "old-refresh", workspaceId: "ws-001",
  });
  let refreshCalls = 0;
  let sessionExpired = false;
  const client = createApiClient({
    sessionStore: store,
    onAuthExpired: () => { sessionExpired = true; },
    fetchImpl: async (input, init) => {
      if (String(input).endsWith("/auth/refresh")) {
        return ++refreshCalls === 1
          ? Response.json({}, { status: 503 })
          : Response.json({ access_token: "fresh-access", refresh_token: "fresh-refresh" });
      }
      return new Headers(init?.headers).get("Authorization") === "Bearer fresh-access"
        ? sseResponse(frame("mail.synced", synced))
        : Response.json({}, { status: 401 });
    },
  });
  const subscription = client.subscribeWorkspaceEvents({
    signal: controller.signal,
    onEvent: () => controller.abort(),
  });

  await nextTurn();
  assert.equal(refreshCalls, 1);
  assert.equal(store.getRefreshToken(), "old-refresh");
  assert.equal(store.getWorkspaceId(), "ws-001");
  t.mock.timers.tick(999);
  await nextTurn();
  assert.equal(refreshCalls, 1);
  t.mock.timers.tick(1);
  await subscription;
  assert.equal(refreshCalls, 2);
  assert.equal(store.getAccessToken(), "fresh-access");
  assert.equal(sessionExpired, false);
});

test("SSE abort during shared refresh leaves the JSON request able to finish", { timeout: 2000 }, async (t) => {
  const controller = new AbortController();
  t.after(() => controller.abort());
  const refresh = Promise.withResolvers<Response>();
  const store = new MemorySessionStore({ accessToken: "expired-access", refreshToken: "old-refresh" });
  const endpointCalls: string[] = [];
  let cancelled = false;
  const expiredStream = new Response(new ReadableStream({
    cancel() {
      cancelled = true;
    },
  }), { status: 401 });
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input, init) => {
      const path = new URL(String(input)).pathname;
      endpointCalls.push(path);
      if (path === "/auth/refresh") return refresh.promise;
      if (path === "/events/stream") return expiredStream;
      return new Headers(init?.headers).get("Authorization") === "Bearer expired-access"
        ? Response.json({}, { status: 401 })
        : Response.json([]);
    },
  });

  const subscription = client.subscribeWorkspaceEvents({ signal: controller.signal, onEvent() {} });
  const accounts = client.listAccounts();
  try {
    await nextTurn();
    controller.abort();
    await subscription;
    assert.ok(cancelled);
    assert.equal(store.getAccessToken(), "expired-access");
  } finally {
    refresh.resolve(Response.json({ access_token: "fresh-access", refresh_token: "fresh-refresh" }));
  }

  assert.deepEqual(await accounts, []);
  assert.equal(store.getAccessToken(), "fresh-access");
  assert.equal(endpointCalls.filter((path) => path === "/events/stream").length, 1);
  assert.equal(endpointCalls.filter((path) => path === "/auth/refresh").length, 1);
});

for (const logInAgain of [false, true]) {
  const scenario = logInAgain ? "a new login replaces it" : "the user logs out";
  test(`SSE cannot restore an old session after ${scenario}`, { timeout: 2000 }, async (t) => {
    const controller = new AbortController();
    t.after(() => controller.abort());
    const refreshStarted = Promise.withResolvers<void>();
    const refresh = Promise.withResolvers<Response>();
    const store = new MemorySessionStore({
      accessToken: "expired-access",
      refreshToken: "old-refresh",
      workspaceId: "old-workspace",
    });
    let eventRequests = 0;
    let expirationNotifications = 0;
    const client = createApiClient({
      sessionStore: store,
      onAuthExpired: () => { expirationNotifications += 1; },
      fetchImpl: async (input) => {
        const path = new URL(String(input)).pathname;
        if (path === "/auth/refresh") {
          refreshStarted.resolve();
          return refresh.promise;
        }
        if (path === "/auth/token") {
          return Response.json({ access_token: "new-access", refresh_token: "new-refresh" });
        }
        if (path === "/auth/me") return Response.json({ workspaces: [{ id: "new-workspace" }] });
        assert.equal(path, "/events/stream");
        eventRequests += 1;
        return Response.json({}, { status: 401 });
      },
    });

    const subscription = client.subscribeWorkspaceEvents({ signal: controller.signal, onEvent() {} });
    await refreshStarted.promise;
    client.logout();
    if (logInAgain) await client.login("new@example.test", "test-password");
    refresh.resolve(Response.json({ access_token: "late-access", refresh_token: "late-refresh" }));
    await subscription;

    assert.equal(store.getAccessToken(), logInAgain ? "new-access" : null);
    assert.equal(store.getRefreshToken(), logInAgain ? "new-refresh" : null);
    assert.equal(store.getWorkspaceId(), logInAgain ? "new-workspace" : null);
    assert.equal(eventRequests, 1);
    assert.equal(expirationNotifications, 0);
  });
}

test("SSE stops without retrying on a workspace denial", { timeout: 2000 }, async (t) => {
  const controller = new AbortController();
  t.after(() => controller.abort());
  const paths: string[] = [];
  const client = createApiClient({
    fetchImpl: async (input) => {
      paths.push(new URL(String(input)).pathname);
      return Response.json({ detail: "forbidden" }, { status: 403 });
    },
  });

  await client.subscribeWorkspaceEvents({ signal: controller.signal, onEvent() {} });
  assert.deepEqual(paths, ["/events/stream"]);
});
