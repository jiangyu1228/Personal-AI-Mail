"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  PenSquare,
  Send,
  ShieldCheck,
  Sparkles,
  X,
  XCircle,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  apiClient,
  type ApprovalItem,
  type EmailAccountItem,
} from "@/lib/api-client";
import { LatestRequestGate } from "@/lib/format";

export interface ComposeInitialValues {
  accountId?: string;
  replyToMessageId?: string | null;
  to?: string;
  cc?: string;
  subject?: string;
  bodyText?: string;
}

function makeIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `send-${crypto.randomUUID()}`;
  }
  return `send-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/**
 * 从收件人输入串（支持英文逗号、中文逗号、分号或换行分隔）拆分为非空数组。
 */
export function splitRecipientInput(raw: string): string[] {
  return raw
    .split(/[,，;\n]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/**
 * 从形如 '张三 <zhang@example.com>' 的发件人字符串提取纯邮箱或原串供回复收件人使用。
 */
export function extractReplyAddress(sender: string): string {
  const angle = sender.match(/<([^<>\s@]+@[^<>\s@]+)>/);
  if (angle?.[1]) {
    return angle[1].trim();
  }
  return sender.trim();
}

export function buildReplySubject(subject: string): string {
  const trimmed = (subject || "").trim();
  if (!trimmed) return "Re: (无主题)";
  return /^re:/i.test(trimmed) ? trimmed : `Re: ${trimmed}`;
}

/**
 * 发送前人工二次确认弹窗：完整展示发件人、To、Cc、主题与纯文本正文，确认后才执行 SMTP。
 */
export function SendApprovalConfirmModal(props: {
  approval: ApprovalItem | null;
  onClose: () => void;
  onSent: (executed: ApprovalItem) => void;
  onRejected: (rejected: ApprovalItem) => void;
  onBackToEdit?: (approval: ApprovalItem) => void;
}) {
  const { approval, onClose, onSent, onRejected, onBackToEdit } = props;
  const [submittingAction, setSubmittingAction] = useState<
    "approve" | "reject" | "back" | null
  >(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setSubmittingAction(null);
    setError(null);
  }, [approval?.id]);

  if (!approval) return null;

  const p = approval.payload || {};
  const toList = p.to_recipients ?? [];
  const ccList = p.cc_recipients ?? [];

  async function handleConfirmSend() {
    if (!approval || submittingAction) return;
    setSubmittingAction("approve");
    setError(null);
    try {
      const res = await apiClient.approveApproval(approval.id);
      onSent(res);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "SMTP 发信失败，该审批单已标记为失败，可重新编辑再发"
      );
      setSubmittingAction(null);
    }
  }

  async function handleReject() {
    if (!approval || submittingAction) return;
    setSubmittingAction("reject");
    setError(null);
    try {
      const res = await apiClient.rejectApproval(approval.id);
      onRejected(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "取消审批单失败");
      setSubmittingAction(null);
    }
  }

  async function handleBackToEdit() {
    if (!approval || !onBackToEdit || submittingAction) return;
    setSubmittingAction("back");
    setError(null);
    try {
      if (approval.status === "pending") {
        await apiClient.rejectApproval(approval.id);
      }
      onBackToEdit(approval);
    } catch (err) {
      setError(err instanceof Error ? err.message : "返回编辑失败");
      setSubmittingAction(null);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-send-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
    >
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl">
        <div className="flex items-center justify-between border-b bg-amber-50/70 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-amber-700" />
            <div>
              <h2
                id="confirm-send-title"
                className="text-sm font-semibold text-foreground"
              >
                发送前人工二次确认
              </h2>
              <p className="text-xs text-muted-foreground">
                请仔细核对以下收件人、主题与完整正文，点击「确认并立即发送」后将通过 QQ SMTP 真实发出
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={submittingAction !== null}
            className="rounded-md p-1 text-muted-foreground hover:text-foreground disabled:opacity-50"
            aria-label="关闭确认窗口"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-3 overflow-y-auto p-5 text-sm">
          {error && (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-700"
            >
              {error}
            </div>
          )}

          <div className="space-y-1.5 rounded-lg border bg-muted/30 p-3.5 text-xs">
            <p>
              <strong className="text-foreground">发件账号：</strong>
              {p.account_email || p.account_id || "-"}
            </p>
            <p className="break-all">
              <strong className="text-foreground">收件人（To）：</strong>
              {toList.join(", ") || "-"}
            </p>
            {ccList.length > 0 && (
              <p className="break-all">
                <strong className="text-foreground">抄送（Cc）：</strong>
                {ccList.join(", ")}
              </p>
            )}
            <p className="break-words">
              <strong className="text-foreground">邮件主题：</strong>
              {p.subject || "(无主题)"}
            </p>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <span>完整纯文本正文预览</span>
              <Badge variant="warning">待人工确认</Badge>
            </div>
            <div className="max-h-64 overflow-y-auto rounded-lg border bg-background p-3.5">
              <pre className="whitespace-pre-wrap break-words font-sans text-sm leading-relaxed text-foreground">
                {p.body_text || "(空正文)"}
              </pre>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t bg-card px-5 py-3">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={submittingAction !== null}
            onClick={() => void handleReject()}
            className="text-red-600 hover:bg-red-50 hover:text-red-700"
          >
            <XCircle className="h-4 w-4" />
            {submittingAction === "reject" ? "正在驳回…" : "取消并驳回"}
          </Button>

          <div className="flex items-center gap-2">
            {onBackToEdit && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={submittingAction !== null}
                onClick={() => void handleBackToEdit()}
              >
                返回修改
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              disabled={submittingAction !== null}
              onClick={() => void handleConfirmSend()}
            >
              <CheckCircle2 className="h-4 w-4" />
              {submittingAction === "approve"
                ? "正在通过 SMTP 发送…"
                : "确认并立即发送"}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}

/**
 * 写新邮件 / 回复邮件编辑器模态框（含 AI 辅助拟稿，提交后流转至人工二次确认弹窗）。
 */
export function ComposeMailModal(props: {
  open: boolean;
  accounts: EmailAccountItem[];
  initialValues?: ComposeInitialValues | null;
  onClose: () => void;
  onSentSuccess: (executed: ApprovalItem) => void;
}) {
  const { open, accounts, initialValues, onClose, onSentSuccess } = props;
  const connectedAccounts = accounts.filter(
    (a) => a.connection_status === "connected"
  );

  const [accountId, setAccountId] = useState("");
  const [toInput, setToInput] = useState("");
  const [ccInput, setCcInput] = useState("");
  const [subject, setSubject] = useState("");
  const [bodyText, setBodyText] = useState("");
  const [draftInstruction, setDraftInstruction] = useState("");

  const [drafting, setDrafting] = useState(false);
  const [creatingApproval, setCreatingApproval] = useState(false);
  const [pendingApproval, setPendingApproval] = useState<ApprovalItem | null>(
    null
  );
  const [error, setError] = useState<string | null>(null);
  const [draftHint, setDraftHint] = useState<string | null>(null);

  const draftGateRef = useRef(new LatestRequestGate());
  const idempotencyRef = useRef<{ fingerprint: string; key: string } | null>(
    null
  );

  useEffect(() => {
    if (!open) {
      draftGateRef.current.next();
      setDrafting(false);
      setCreatingApproval(false);
      setPendingApproval(null);
      setError(null);
      setDraftHint(null);
      return;
    }
    const defaultAcc =
      initialValues?.accountId ||
      connectedAccounts[0]?.id ||
      accounts[0]?.id ||
      "";
    setAccountId(defaultAcc);
    setToInput(initialValues?.to ?? "");
    setCcInput(initialValues?.cc ?? "");
    setSubject(initialValues?.subject ?? "");
    setBodyText(initialValues?.bodyText ?? "");
    setDraftInstruction("");
    setError(null);
    setDraftHint(null);
    idempotencyRef.current = null;
  }, [open, initialValues]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!open) return null;

  const replyToMessageId = initialValues?.replyToMessageId ?? null;

  async function handleGenerateDraft() {
    if (!replyToMessageId || drafting) return;
    const ticket = draftGateRef.current.next();
    setDrafting(true);
    setError(null);
    setDraftHint(null);
    try {
      const draft = await apiClient.draftReply(
        replyToMessageId,
        draftInstruction
      );
      if (!draftGateRef.current.isLatest(ticket)) return;
      if (!subject.trim()) {
        setSubject(draft.subject);
      }
      setBodyText(draft.body_text);
      idempotencyRef.current = null;
      setDraftHint(`已由 ${draft.model_name} 生成草稿，请审阅修改后再提交确认。`);
    } catch (err) {
      if (!draftGateRef.current.isLatest(ticket)) return;
      setError(
        err instanceof Error ? err.message : "AI 辅助拟稿失败，请手动编写回复"
      );
    } finally {
      if (draftGateRef.current.isLatest(ticket)) {
        setDrafting(false);
      }
    }
  }

  async function handleSubmitForApproval(e: FormEvent) {
    e.preventDefault();
    if (creatingApproval) return;
    setError(null);

    const toRecipients = splitRecipientInput(toInput);
    const ccRecipients = splitRecipientInput(ccInput);
    if (!accountId) {
      setError("请先绑定并选择处于已连接状态的 QQ 发件邮箱");
      return;
    }
    if (toRecipients.length === 0) {
      setError("请至少填写一位收件人邮箱地址");
      return;
    }

    const fp = JSON.stringify({
      accountId,
      replyToMessageId,
      toRecipients,
      ccRecipients,
      subject: subject.trim(),
      bodyText,
    });
    if (!idempotencyRef.current || idempotencyRef.current.fingerprint !== fp) {
      idempotencyRef.current = {
        fingerprint: fp,
        key: makeIdempotencyKey(),
      };
    }

    setCreatingApproval(true);
    try {
      const approval = await apiClient.createSendMailApproval({
        idempotency_key: idempotencyRef.current.key,
        account_id: accountId,
        reply_to_message_id: replyToMessageId,
        to_recipients: toRecipients,
        cc_recipients: ccRecipients,
        subject: subject.trim(),
        body_text: bodyText,
      });
      setPendingApproval(approval);
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建发信审批单失败");
    } finally {
      setCreatingApproval(false);
    }
  }

  if (pendingApproval) {
    return (
      <SendApprovalConfirmModal
        approval={pendingApproval}
        onClose={() => {
          setPendingApproval(null);
          onClose();
        }}
        onSent={(executed) => {
          setPendingApproval(null);
          onSentSuccess(executed);
        }}
        onRejected={() => {
          setPendingApproval(null);
          onClose();
        }}
        onBackToEdit={() => {
          idempotencyRef.current = null;
          setPendingApproval(null);
        }}
      />
    );
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="compose-mail-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4"
    >
      <div className="flex max-h-[92vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl">
        <div className="flex items-center justify-between border-b px-5 py-3.5">
          <div className="flex items-center gap-2">
            <PenSquare className="h-4 w-4 text-primary" />
            <h2 id="compose-mail-title" className="text-sm font-semibold">
              {replyToMessageId ? "回复邮件" : "写新邮件"}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-muted-foreground hover:text-foreground"
            aria-label="关闭写信窗口"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form
          onSubmit={handleSubmitForApproval}
          className="flex flex-1 flex-col overflow-hidden"
        >
          <div className="flex-1 space-y-3.5 overflow-y-auto p-5">
            {error && (
              <div
                role="alert"
                className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2 text-xs text-red-700"
              >
                {error}
              </div>
            )}
            {draftHint && (
              <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2 text-xs text-emerald-800">
                {draftHint}
              </div>
            )}

            {/* 回复模式下展示 AI 辅助拟稿工具栏 */}
            {replyToMessageId && (
              <div className="rounded-lg border bg-primary/5 p-3 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-1.5 text-xs font-medium text-foreground">
                    <Sparkles className="h-3.5 w-3.5 text-primary" />
                    AI 辅助拟稿（仅生成草稿填入下方编辑框，不自动发送）
                  </span>
                </div>
                <div className="flex flex-col gap-2 sm:flex-row">
                  <Input
                    value={draftInstruction}
                    onChange={(e) => setDraftInstruction(e.target.value)}
                    placeholder="可选输入回复要点，例如：确认周五下午三点参会，并请对方提前发议程"
                    className="bg-background text-xs"
                  />
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    disabled={drafting}
                    onClick={() => void handleGenerateDraft()}
                    className="shrink-0"
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    {drafting ? "正在拟稿…" : "AI 生成草稿"}
                  </Button>
                </div>
              </div>
            )}

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label htmlFor="compose-account">发件 QQ 邮箱</Label>
                <select
                  id="compose-account"
                  value={accountId}
                  onChange={(e) => setAccountId(e.target.value)}
                  className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  required
                >
                  {connectedAccounts.length === 0 ? (
                    <option value="">暂无已连接邮箱，请先绑定</option>
                  ) : (
                    connectedAccounts.map((acc) => (
                      <option key={acc.id} value={acc.id}>
                        {acc.email_address}
                      </option>
                    ))
                  )}
                </select>
              </div>
              <div className="space-y-1">
                <Label htmlFor="compose-to">收件人（To，多个用逗号分隔）</Label>
                <Input
                  id="compose-to"
                  value={toInput}
                  onChange={(e) => setToInput(e.target.value)}
                  placeholder="recipient@example.com"
                  required
                />
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label htmlFor="compose-cc">抄送（Cc，可选）</Label>
                <Input
                  id="compose-cc"
                  value={ccInput}
                  onChange={(e) => setCcInput(e.target.value)}
                  placeholder="cc@example.com"
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="compose-subject">邮件主题</Label>
                <Input
                  id="compose-subject"
                  value={subject}
                  onChange={(e) => setSubject(e.target.value)}
                  placeholder="请输入邮件主题"
                  maxLength={500}
                />
              </div>
            </div>

            <div className="space-y-1">
              <Label htmlFor="compose-body">邮件纯文本正文</Label>
              <textarea
                id="compose-body"
                rows={9}
                value={bodyText}
                onChange={(e) => setBodyText(e.target.value)}
                placeholder="在此输入邮件正文内容…"
                className="flex w-full rounded-md border border-input bg-background px-3 py-2 text-sm shadow-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              />
            </div>
          </div>

          <div className="flex items-center justify-between border-t bg-card px-5 py-3">
            <span className="text-xs text-muted-foreground">
              点击下一步将进入人工二次确认，确认前不会触发 SMTP 发信
            </span>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={onClose}
              >
                取消
              </Button>
              <Button
                type="submit"
                size="sm"
                disabled={creatingApproval || connectedAccounts.length === 0}
              >
                <Send className="h-3.5 w-3.5" />
                {creatingApproval ? "正在生成确认单…" : "下一步：人工确认发送"}
              </Button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
