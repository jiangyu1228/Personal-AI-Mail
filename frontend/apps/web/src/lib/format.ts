import type { MailSearchMode, MailSortBy } from "./api-client.ts";

/**
 * 格式化字节大小为可读字符串。
 */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * 将 ISO 时间字符串格式化为用户本地时区的简明时间。
 */
export function formatMailDate(isoString: string | null | undefined): string {
  if (!isoString) return "-";
  const dt = new Date(isoString);
  if (Number.isNaN(dt.getTime())) return isoString;
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(dt);
}

/**
 * 从 RFC 5987 Content-Disposition 响应头提取 UTF-8 文件名。
 */
export function parseFilenameFromDisposition(
  disposition: string | null,
  fallback: string
): string {
  if (!disposition) return fallback;
  const utf8Match = disposition.match(/filename\*=UTF-8''([^;\s]+)/i);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1]);
    } catch {
      return utf8Match[1];
    }
  }
  const plainMatch = disposition.match(/filename="?([^";]+)"?/i);
  return plainMatch?.[1]?.trim() || fallback;
}

/**
 * 判断同步任务是否已进入终态（已完成或失败中断）。
 */
export function isTerminalSyncStatus(status: string | null | undefined): boolean {
  return status === "completed" || status === "failed";
}

export interface MailViewSignatureParams {
  accountId: string;
  quickFilter: string;
  aiFilter: string;
  appliedQuery: string;
  sender: string;
  hasAttachment: string;
  dateFrom: string;
  dateTo: string;
  searchScope: string;
  searchMode?: MailSearchMode;
  sortBy: string;
  page: number;
}

/**
 * 基于当前邮箱筛选条件与分页状态构造确定性视图签名，用于识别异步回调返回时视图是否已切换。
 */
export function buildMailViewSignature(params: MailViewSignatureParams): string {
  return JSON.stringify([
    params.accountId || "",
    params.quickFilter || "all",
    params.aiFilter || "all",
    params.appliedQuery || "",
    params.sender.trim(),
    params.hasAttachment || "any",
    params.dateFrom || "",
    params.dateTo || "",
    params.searchScope || "all",
    params.searchMode ?? "keyword",
    params.sortBy || "received_at_desc",
    params.page,
  ]);
}

/**
 * 判断异步操作返回时的当前视图签名是否仍与发起操作时一致。
 */
export function isViewUnchanged(
  startedSignature: string,
  currentSignature: string
): boolean {
  return startedSignature === currentSignature;
}

/**
 * 仅保留仍存在于最新列表结果中的已选邮件 ID，防止同视图后台刷新误清空用户当前勾选。
 */
export function pruneSelectedIds(
  selectedIds: readonly string[],
  visibleIds: Iterable<string>
): string[] {
  if (selectedIds.length === 0) return [];
  const visibleSet =
    visibleIds instanceof Set ? visibleIds : new Set(visibleIds);
  return selectedIds.filter((id) => visibleSet.has(id));
}

/**
 * 最新异步请求序号门控，防止连续点击切换邮件详情或视图时旧响应覆盖新响应。
 */
export class LatestRequestGate {
  private seq = 0;

  next(): number {
    this.seq += 1;
    return this.seq;
  }

  isLatest(ticket: number): boolean {
    return ticket === this.seq;
  }

  /**
   * 校验请求序号为最新且当前视图签名仍与发起请求时一致，避免旧视图或过时响应覆盖当前列表。
   */
  isLatestForView(
    ticket: number,
    expectedSignature: string,
    currentSignature: string
  ): boolean {
    return (
      this.isLatest(ticket) &&
      isViewUnchanged(expectedSignature, currentSignature)
    );
  }
}

/**
 * 将收件人输入串按顶层逗号/中文逗号/分号/换行拆分，保留双引号与尖括号内部的逗号。
 */
export function splitRecipientInput(raw: string): string[] {
  const results: string[] = [];
  let buf = "";
  let inQuotes = false;
  let angleDepth = 0;

  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    if (ch === '"' && raw[i - 1] !== "\\") {
      inQuotes = !inQuotes;
      buf += ch;
      continue;
    }
    if (!inQuotes) {
      if (ch === "<") {
        angleDepth += 1;
        buf += ch;
        continue;
      }
      if (ch === ">" && angleDepth > 0) {
        angleDepth -= 1;
        buf += ch;
        continue;
      }
      if (
        angleDepth === 0 &&
        (ch === "," || ch === "，" || ch === ";" || ch === "；" || ch === "\n")
      ) {
        const trimmed = buf.trim();
        if (trimmed) results.push(trimmed);
        buf = "";
        continue;
      }
    }
    buf += ch;
  }

  const tail = buf.trim();
  if (tail) results.push(tail);
  return results;
}

/**
 * 从发件人头稳健提取真实的末尾邮箱地址（防御展示名内嵌伪造 <email> 欺骗）。
 */
export function extractReplyAddress(sender: string): string {
  const trimmed = (sender || "").trim();
  const trailing = trimmed.match(/<([^<>\s@]+@[^<>\s@]+)>\s*$/);
  if (trailing?.[1]) {
    return trailing[1].trim();
  }
  const allAngles = [...trimmed.matchAll(/<([^<>\s@]+@[^<>\s@]+)>/g)];
  if (allAngles.length > 0) {
    return allAngles[allAngles.length - 1][1].trim();
  }
  return trimmed;
}

export function buildReplySubject(subject: string): string {
  const trimmed = (subject || "").trim();
  if (!trimmed) return "Re: (无主题)";
  return /^re:/i.test(trimmed) ? trimmed : `Re: ${trimmed}`;
}

/** 语义查询默认按相关度排序，显式日期顺序在模式切换时仍然生效。 */
export function resolveMailSortBy(
  query: string,
  mode: MailSearchMode,
  sortBy?: MailSortBy
): MailSortBy {
  if (sortBy === "received_at_asc" || sortBy === "received_at_desc") return sortBy;
  return mode === "semantic" && query.trim() ? "relevance" : "received_at_desc";
}

/** 按 Unicode 码点校验去除首尾空白的查询长度，与邮件列表接口一致。 */
export function mailSearchLengthError(query: string): string | null {
  return [...query.trim()].length > 200 ? "搜索内容最多 200 个字符。" : null;
}

/**
 * 将搜索输入按空白拆分为最多 maxTerms 个去重关键词，与后端多词 AND 规则保持一致。
 */
export function splitSearchTerms(raw: string, maxTerms = 5): string[] {
  const parts = (raw || "")
    .trim()
    .split(/\s+/)
    .filter((token) => token.length > 0);
  return parts.slice(0, Math.max(1, maxTerms));
}

function escapeRegExp(literal: string): string {
  return literal.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export interface HighlightSegment {
  text: string;
  matched: boolean;
}

/**
 * 优先高亮摘录中的实际匹配词，按字面匹配并忽略大小写。
 */
export function buildHighlightSegments(
  text: string,
  terms: string[],
  matchedTerm?: string | null
): HighlightSegment[] {
  if (!text) return [];
  const preferred = matchedTerm?.trim();
  const sourceTerms = preferred ? [preferred] : terms;
  const cleaned = Array.from(
    new Set(sourceTerms.map((t) => t.trim()).filter((t) => t.length > 0))
  ).sort((a, b) => b.length - a.length);
  if (cleaned.length === 0) {
    return [{ text, matched: false }];
  }

  const pattern = new RegExp(`(${cleaned.map(escapeRegExp).join("|")})`, "gi");
  const segments: HighlightSegment[] = [];
  let lastIndex = 0;

  for (const match of text.matchAll(pattern)) {
    const idx = match.index ?? 0;
    const hit = match[0];
    if (!hit) continue;
    if (idx > lastIndex) {
      segments.push({ text: text.slice(lastIndex, idx), matched: false });
    }
    segments.push({ text: hit, matched: true });
    lastIndex = idx + hit.length;
  }

  if (lastIndex < text.length) {
    segments.push({ text: text.slice(lastIndex), matched: false });
  }
  return segments.length > 0 ? segments : [{ text, matched: false }];
}
