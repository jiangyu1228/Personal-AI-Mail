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

/**
 * 最新异步请求序号门控，防止连续点击切换邮件详情时旧响应覆盖新响应。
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
