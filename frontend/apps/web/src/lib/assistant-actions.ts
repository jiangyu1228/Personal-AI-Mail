export type AssistantAction = "search" | "compose" | "reply" | "revise";

/** 只将明确的写作和检索要求路由到界面，无法判定时交给用户选择。 */
export function detectAssistantAction(value: string): AssistantAction | null {
  const text = value.trim().replace(/^(?:请(?:帮我)?|帮我|could you\s+|please\s+)/i, "").trim();
  if (/^(?:查找|查一下|查邮件|找|检索|搜|find\b|search\b|look (?:up|for)\b|show (?:me )?(?:emails?|messages?)\b)/i.test(text)) return "search";
  if (/^(?:(?:用|以)(?:中|英)文\s*)?(?:回复|回信|回一下|答复|reply\b|respond\b)/i.test(text)) return "reply";
  if (/^(?:写|起草|拟(?:一封|封|稿)|(?:给|向).{1,100}?(?:写|发一封)|compose\b|draft\b|write\b)/i.test(text)) return "compose";
  if (/^(?:再.{0,8}(?:简短|简洁|正式|委婉)|改(?:写|成|为|短)|润色|缩短|精简|翻译|revise\b|rewrite\b|shorten\b|translate\b|make (?:it|this|the draft)\b)/i.test(text)) return "revise";
  return null;
}

/** 区分编辑原草稿和新建草稿，避免阅读另一封邮件后悄然换掉回复对象。 */
export function draftDisposition(
  action: Exclude<AssistantAction, "search">,
  draft: { replyToMessageId?: string | null } | null,
  selectedId: string | null
): "start" | "resume" | "replace" | "select-message" | "select-draft" {
  if (action === "revise") return draft ? "resume" : "select-draft";
  if (action === "reply" && !selectedId) return "select-message";
  if (action === "reply" && draft?.replyToMessageId === selectedId) return "resume";
  return draft ? "replace" : "start";
}

/** 只预填明确标为收件人的单个地址，姓名、正文中的地址和多地址均留给用户核对。 */
export function explicitRecipient(instruction: string): string {
  const addresses = instruction.match(/[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)+/gi);
  if (addresses?.length !== 1) return "";
  const address = addresses[0];
  const prefix = instruction.slice(0, instruction.indexOf(address));
  return /(?:给|致|寄给|\bto)\s*$/i.test(prefix) ? address : "";
}
