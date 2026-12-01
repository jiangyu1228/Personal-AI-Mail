import type { apiClient, ReplyDraftResult } from "./api-client.ts";
import { splitRecipientInput } from "./format.ts";

type DraftRequest = Parameters<typeof apiClient.composeDraft>[0];

export interface ComposeInitialValues {
  accountId?: string;
  replyToMessageId?: string | null;
  to?: string;
  cc?: string;
  subject?: string;
  bodyText?: string;
  assistantInstruction?: string;
  assistantLanguage?: DraftRequest["language"];
}

type EditorDraft = Required<Omit<ComposeInitialValues, "assistantLanguage">> &
  Pick<ComposeInitialValues, "assistantLanguage">;

type Generation =
  | { status: "idle"; message?: string }
  | { status: "pending"; request: DraftRequest }
  | { status: "candidate"; result: ReplyDraftResult }
  | { status: "error"; message: string };

export interface ComposeEditorState {
  draft: EditorDraft;
  generation: Generation;
}

type EditorAction =
  | { type: "edit"; changes: Partial<Omit<EditorDraft, "replyToMessageId">> }
  | { type: "generate" | "adopt" | "discard" }
  | { type: "generated"; request: DraftRequest; result: ReplyDraftResult }
  | { type: "failed"; request: DraftRequest; message: string };

/** 仅在打开编辑器时读取初始快照；回复的发件账号由选定的原邮件提供。 */
export function createComposeEditor(
  initial: ComposeInitialValues | null | undefined,
  defaultAccountId: string
): ComposeEditorState {
  return {
    draft: {
      accountId: initial?.accountId || (initial?.replyToMessageId ? "" : defaultAccountId),
      replyToMessageId: initial?.replyToMessageId ?? null,
      to: initial?.to ?? "",
      cc: initial?.cc ?? "",
      subject: initial?.subject ?? "",
      bodyText: initial?.bodyText ?? "",
      assistantInstruction: initial?.assistantInstruction ?? "",
      assistantLanguage: initial?.assistantLanguage,
    },
    generation: { status: "idle" },
  };
}

/** 只有显式采用才能修改原稿；按请求对象区分内容相同的两次生成。 */
export function reduceComposeEditor(state: ComposeEditorState, action: EditorAction): ComposeEditorState {
  const { draft, generation } = state;
  switch (action.type) {
    case "edit": {
      const next = { ...draft, ...action.changes };
      const inputsChanged = next.subject !== draft.subject || next.bodyText !== draft.bodyText ||
        next.accountId !== draft.accountId || next.assistantInstruction !== draft.assistantInstruction ||
        next.assistantLanguage !== draft.assistantLanguage;
      if (!inputsChanged && next.to === draft.to && next.cc === draft.cc) return state;
      if (!inputsChanged || generation.status === "idle") return { draft: next, generation };
      return {
        draft: next,
        generation: { status: "idle", message: "草稿已修改，可以按当前内容重新生成候选稿。" },
      };
    }
    case "generate": {
      const instruction = draft.assistantInstruction.trim() ||
        (draft.replyToMessageId ? "请根据原邮件起草回复。" : "");
      if (!instruction || !draft.accountId || generation.status === "pending") return state;
      const request: DraftRequest = { account_id: draft.accountId, instruction };
      if (draft.replyToMessageId) request.reply_to_message_id = draft.replyToMessageId;
      if (draft.assistantLanguage) request.language = draft.assistantLanguage;
      if (draft.subject || draft.bodyText) {
        request.draft = { subject: draft.subject, body_text: draft.bodyText };
      }
      return { draft, generation: { status: "pending", request } };
    }
    case "generated":
    case "failed": {
      if (generation.status !== "pending" || generation.request !== action.request) return state;
      if (action.type === "failed") return { draft, generation: { status: "error", message: action.message } };
      const result = action.result;
      if (typeof result?.subject !== "string" || result.subject.length > 500 ||
          typeof result.body_text !== "string" || !result.body_text.trim() || result.body_text.length > 50000 ||
          typeof result.model_name !== "string") {
        return { draft, generation: { status: "error", message: "拟稿服务返回的内容无效，请重试或继续手写。" } };
      }
      return { draft, generation: { status: "candidate", result } };
    }
    case "adopt": {
      if (generation.status !== "candidate") return state;
      const { subject, body_text } = generation.result;
      return {
        draft: { ...draft, subject, bodyText: body_text },
        generation: { status: "idle", message: "已采用候选稿，可以继续编辑或提交人工确认。" },
      };
    }
    case "discard":
      return { draft, generation: { status: "idle" } };
  }
}

/** 提取原有审批指纹使用的字段，正文逐字保留。 */
export function prepareSendContent(draft: EditorDraft) {
  const toRecipients = splitRecipientInput(draft.to);
  const ccRecipients = splitRecipientInput(draft.cc);
  if (!toRecipients.length) throw new Error("请至少填写一位收件人邮箱地址");
  const mailbox = /^[^<>\s@,;]+@[^<>\s@,;]+\.[^<>\s@,;]+$/u;
  for (const recipient of [...toRecipients, ...ccRecipients]) {
    const named = recipient.match(/^[^<>@\r\n]*<([^<>]+)>$/u);
    if (!mailbox.test(named?.[1] ?? recipient)) {
      throw new Error("请为每位收件人和抄送人填写完整的邮箱地址");
    }
  }
  return {
    accountId: draft.accountId,
    replyToMessageId: draft.replyToMessageId,
    toRecipients,
    ccRecipients,
    subject: draft.subject.trim(),
    bodyText: draft.bodyText,
  };
}
