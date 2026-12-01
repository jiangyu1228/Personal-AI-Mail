import type { MailMessageListItem } from "./api-client";

export interface AssistantPosition {
  left: number;
  top: number;
}

interface Size {
  width: number;
  height: number;
}

/** 图标和浮窗保留 12px 边距，空间不足时优先保留左上角。 */
export function clampAssistantPosition(position: AssistantPosition, panel: Size, viewport: Size): AssistantPosition {
  const margin = 12;
  return {
    left: Math.max(margin, Math.min(position.left, viewport.width - panel.width - margin)),
    top: Math.max(margin, Math.min(position.top, viewport.height - panel.height - margin)),
  };
}

export const assistantMatchSourceLabels = {
  body: "正文",
  subject: "主题",
  sender: "发件人",
  ai: "AI 摘要",
  unlabeled: "无摘录",
} as const;

type MatchSource = keyof typeof assistantMatchSourceLabels;

/** 每封只按返回的摘录统计一次，旧数据缺少摘录时也计入本页总数。 */
export function summarizeAssistantMatches(messages: ReadonlyArray<Pick<MailMessageListItem, "match_excerpt">>) {
  const counts = { body: 0, subject: 0, sender: 0, ai: 0, unlabeled: 0 };
  for (const { match_excerpt: excerpt } of messages) {
    const source = excerpt?.source;
    counts[source && Object.hasOwn(counts, source) ? source : "unlabeled"] += 1;
  }
  return (Object.keys(counts) as MatchSource[]).flatMap((source) =>
    counts[source] ? [{ source, label: assistantMatchSourceLabels[source], count: counts[source] }] : [],
  );
}
