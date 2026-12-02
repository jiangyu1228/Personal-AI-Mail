import type { MailSearchMode } from "./api-client.ts";
import { mailSearchLengthError } from "./format.ts";

export interface AssistantSearchResult {
  query: string;
  searchMode: MailSearchMode;
  sender?: string;
  hasAttachment?: boolean;
  dateFrom?: string;
  dateTo?: string;
  conflicts?: string[];
  choices?: SearchChoice[][];
}

export interface SearchChoice {
  label: string;
  fields: Partial<Pick<AssistantSearchResult, "sender" | "dateFrom" | "dateTo" | "hasAttachment">>;
}

/** 将本地自然日格式化为筛选器使用的日期。 */
function dayKey(date: Date) {
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0")].join("-");
}

/** 提取中英文条件，保留下来的引号文本走关键词检索，其余查询文本走语义检索。 */
export function parseAssistantSearch(text: string, now = new Date()): AssistantSearchResult {
  const result: AssistantSearchResult = { query: "", searchMode: "keyword" };
  const literals: string[] = [];
  const restore = (word: string) => word.replace(/\u0001(\d+)\u0002/g, (_, index) => literals[Number(index)]);
  let rest = text.replace(/["“]([^"”]+)["”]/g, (_, literal) => "\u0001" + (literals.push(literal) - 1) + "\u0002");
  const choices: SearchChoice[][] = [];
  const senders = new Set<string>();
  const attachment = new Set<boolean>();
  const periods: [string,string][] = [];
  rest = rest.replace(
    /^\s*(?:(?:请(?:帮我)?|帮我)\s*(?:搜一下|搜索|查一下|查找|找|查)|搜一下|查一下|(?:搜索|查找|找|查)(?:(?:电子)?邮件(?=\s|\u0001|$)|(?=\s|\u0001|上周|本周|昨天|今天|(?:有|无|没有|带)附件))|(?:搜索|查找|找)(?=[^\s、，,]+?发来))\s*/,
    ""
  );
  rest = rest.replace(/^\s*\b(?:find|search)(?:\s+(?:for\s+)?(?:emails?|messages?))?\b\s*/i, "");
  rest = rest.replace(/([^\s、，,]+?)\s*(上周|本周|昨天|今天)?发来的?[、，,]?/g, (_, sender, date) => { senders.add(restore(sender)); return " " + (date ?? "") + " "; });
  rest = rest.replace(/(?:\bfrom\s+)?(\blast week\b|\bthis week\b|\byesterday\b|\btoday\b|上周|本周|昨天|今天)/gi, (_, token: string) => {
    const start = new Date(now);
    const weekly = /week|周/i.test(token);
    const offset = weekly ? -((start.getDay() + 6) % 7) - (/last|上/i.test(token) ? 7 : 0) : /yesterday|昨/i.test(token) ? -1 : 0;
    start.setDate(start.getDate() + offset);
    const end = new Date(start);
    if (weekly) end.setDate(end.getDate() + 6);
    periods.push([dayKey(start), dayKey(end)]);
    return " ";
  });
  rest = rest.replace(/\bfrom\s+(\S+)/gi, (_, sender) => { senders.add(restore(sender)); return " "; });
  rest = rest.replace(/(?:没有|无|有|带)附件的?|\b(?:without|with) attachments?\b/gi, token => { attachment.add(!/没有|无|without/i.test(token)); return " "; });
  if (senders.size === 1) result.sender = [...senders][0];
  else if (senders.size > 1) choices.push([...senders].map(sender => ({label: sender, fields: {sender}})));
  if (attachment.size === 1) result.hasAttachment = [...attachment][0];
  else if (attachment.size > 1) choices.push([...attachment].map(hasAttachment => ({label: hasAttachment ? "有附件" : "无附件", fields: {hasAttachment}})));
  if (periods.length) {
    const from = periods.map(period => period[0]).sort().at(-1)!;
    const to = periods.map(period => period[1]).sort()[0];
    if (from <= to) Object.assign(result, {dateFrom:from, dateTo:to});
    else choices.push(periods.map(([dateFrom, dateTo]) => ({label: dateFrom + " 至 " + dateTo, fields: {dateFrom, dateTo}})));
  }
  if (choices.length) {
    result.choices = choices;
    result.conflicts = choices.map(group => group.map(choice => choice.label).join(" 或 "));
    rest = rest.replace(/\bor\b|或/gi, " ");
  }
  const query = rest
    .replace(/发来的?[、，,]?/g, " ")
    .replace(/(?:的\s*|\s+)(?:电子)?邮件\s*$/, "")
    .replace(/^\s*(?:的|about\b)\s*/i, "")
    .trim()
    .replace(/\s+/g, " ");
  result.query = restore(query);
  if (result.query.trim() && !/\u0001\d+\u0002/.test(query)) {
    result.searchMode = "semantic";
  }
  return result;
}

/** 校验助手的查询长度，并对引号关键词保留最多五个词的提示。 */
export function assistantSearchError({ query, searchMode }: AssistantSearchResult): string | null {
  const lengthError = mailSearchLengthError(query);
  if (lengthError || searchMode === "semantic") return lengthError;
  return query.trim().split(/\s+/).length > 5 ? "请将关键词缩短至五个词以内。" : null;
}

/** 转换当地日期上下界，结束日包含数据库精度下的最后一微秒。 */
export function assistantDateBounds(dateFrom: string, dateTo: string): {dateFrom?: string; dateTo?: string} {
  const bounds: {dateFrom?: string; dateTo?: string} = {};
  for (const [key, value] of [["dateFrom",dateFrom],["dateTo",dateTo]] as const) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) continue;
    const date = new Date(value + "T00:00:00");
    if (dayKey(date) !== value) continue;
    if (key === "dateFrom") bounds.dateFrom = date.toISOString();
    else { date.setDate(date.getDate()+1); bounds.dateTo = new Date(date.getTime()-1).toISOString().replace(".999Z", ".999999Z"); }
  }
  return bounds;
}
