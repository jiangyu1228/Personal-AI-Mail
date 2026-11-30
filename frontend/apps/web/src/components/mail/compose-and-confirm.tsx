"use client";

import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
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
import { pickSenderAccount } from "@/lib/account-display";
import {
  apiClient,
  type ApprovalItem,
  type EmailAccountItem,
} from "@/lib/api-client";
import {
  buildReplySubject,
  extractReplyAddress,
  LatestRequestGate,
  splitRecipientInput,
} from "@/lib/format";

export { buildReplySubject, extractReplyAddress, splitRecipientInput };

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
 * 发送前人工二次确认弹窗，完整展示发件人、收件人、主题与纯文本正文。
 */
export function SendApprovalConfirmModal(props: {
  approval: ApprovalItem | null;
  onClose: (statusMutated?: boolean) => void;
  onSent: (executed: ApprovalItem) => void;
  onRejected: (rejected: ApprovalItem) => void;
  onBackToEdit?: (approval: ApprovalItem) => void;
}) {
  const { approval, onClose, onSent, onRejected, onBackToEdit } = props;
  const [effectiveStatus, setEffectiveStatus] = useState<string>("pending");
  const [statusMutated, setStatusMutated] = useState(false);
  const [submittingAction, setSubmittingAction] = useState<
    "approve" | "reject" | "back" | null
  >(null);
  const [error, setError] = useState<string | null>(null);
  const actionLockRef = useRef(false);
  const approvalId = approval?.id;
  const originalStatus = approval?.status;
  const checkingResult = effectiveStatus === "approved" || effectiveStatus === "status_unknown";

  useEffect(() => {
    actionLockRef.current = false;
    setSubmittingAction(null);
    setError(null);
    setStatusMutated(false);
    setEffectiveStatus(approval?.status || "pending");
  }, [approval?.id, approval?.status]);

  useEffect(() => {
    if (!checkingResult || !approvalId) return;
    let stopped = false;
    let timer: number;
    const checkResult = async () => {
      try {
        const latest = await apiClient.getApproval(approvalId);
        if (stopped) return;
        if (latest.status === "executed") {
          onSent(latest);
          return;
        }
        if (latest.status !== "approved") {
          setEffectiveStatus(latest.status);
          setStatusMutated(latest.status !== originalStatus);
          return;
        }
      } catch {
        if (stopped) return;
      }
      timer = window.setTimeout(checkResult, 2000);
    };
    timer = window.setTimeout(checkResult, 2000);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [approvalId, checkingResult, onSent, originalStatus]);

  if (!approval) return null;

  const p = approval.payload || {};
  const toList = p.to_recipients ?? [];
  const ccList = p.cc_recipients ?? [];
  const isPending = effectiveStatus === "pending";
  const needsReconciliation = effectiveStatus === "needs_reconciliation";
  const canEdit = isPending || effectiveStatus === "failed";

  async function handleConfirmSend() {
    if (!approval || !isPending || actionLockRef.current) return;
    actionLockRef.current = true;
    setSubmittingAction("approve");
    setError(null);
    try {
      const res = await apiClient.approveApproval(approval.id);
      setEffectiveStatus(res.status);
      onSent(res);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "暂时无法确认发送结果，请查看审批记录。"
      );
      try {
        const latest = await apiClient.getApproval(approval.id);
        setEffectiveStatus(latest.status);
        if (latest.status === "executed") {
          onSent(latest);
        }
        if (latest.status !== approval.status) {
          setStatusMutated(true);
        }
      } catch {
        setEffectiveStatus("status_unknown");
        setStatusMutated(true);
      }
      setSubmittingAction(null);
      actionLockRef.current = false;
    }
  }

  async function handleReject() {
    if (!approval || !isPending || actionLockRef.current) return;
    actionLockRef.current = true;
    setSubmittingAction("reject");
    setError(null);
    try {
      const res = await apiClient.rejectApproval(approval.id);
      setEffectiveStatus(res.status);
      onRejected(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "取消审批单失败");
      setSubmittingAction(null);
      actionLockRef.current = false;
    }
  }

  async function handleBackToEdit() {
    if (!approval || !onBackToEdit || !canEdit || actionLockRef.current) return;
    actionLockRef.current = true;
    setSubmittingAction("back");
    setError(null);
    try {
      if (effectiveStatus === "pending") {
        await apiClient.rejectApproval(approval.id);
      }
      onBackToEdit(approval);
    } catch (err) {
      setError(err instanceof Error ? err.message : "返回编辑失败");
      setSubmittingAction(null);
      actionLockRef.current = false;
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-send-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4 backdrop-blur-md"
    >
      <div className="glass-dialog flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl">
        <div className="glass-alert-warn flex items-center justify-between border-x-0 border-t-0 px-5 py-3.5">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="h-5 w-5 shrink-0 text-amber-600 dark:text-amber-300" />
            <div>
              <h2
                id="confirm-send-title"
                className="text-sm font-semibold text-foreground"
              >
                发送前人工二次确认
              </h2>
              <p className="text-xs text-muted-foreground">
                请核对收件人、主题与正文。确认后将通过所选邮箱发送。
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onClose(statusMutated)}
            disabled={submittingAction !== null}
            className="rounded-lg p-1 text-muted-foreground hover:text-foreground disabled:opacity-50"
            aria-label="关闭确认窗口"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-3 overflow-y-auto p-5 text-sm">
          {error && (
            <div
              role="alert"
              className="glass-alert-err rounded-xl px-3.5 py-2.5 text-xs"
            >
              {error}
            </div>
          )}
          {needsReconciliation && (
            <p className="text-xs text-muted-foreground">
              请在发件邮箱核实发送结果，然后前往审批记录结案。
            </p>
          )}

          <div className="glass-subcard space-y-1.5 rounded-xl p-3.5 text-xs">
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
              {effectiveStatus === "failed" ? (
                <Badge variant="destructive">发送失败</Badge>
              ) : effectiveStatus === "executed" ? (
                <Badge variant="success">已发送</Badge>
              ) : needsReconciliation ? (
                <Badge variant="warning">待人工核对</Badge>
              ) : checkingResult ? (
                <Badge variant="warning">正在核实发送结果</Badge>
              ) : (
                <Badge variant="warning">待人工确认</Badge>
              )}
            </div>
            <div className="glass-subcard max-h-64 overflow-y-auto rounded-xl p-3.5">
              <pre className="whitespace-pre-wrap break-words font-sans text-sm leading-relaxed text-foreground">
                {p.body_text || "(空正文)"}
              </pre>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 px-5 py-3">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={!isPending || submittingAction !== null}
            onClick={() => void handleReject()}
            className="text-rose-600 hover:bg-rose-500/10 hover:text-rose-700 dark:text-rose-400"
          >
            <XCircle className="h-4 w-4" />
            {submittingAction === "reject" ? "正在驳回…" : "取消并驳回"}
          </Button>

          <div className="flex items-center gap-2">
            {onBackToEdit && canEdit && (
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
              disabled={!isPending || submittingAction !== null}
              onClick={() => void handleConfirmSend()}
            >
              <CheckCircle2 className="h-4 w-4" />
              {submittingAction === "approve"
                ? "正在发送…"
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
  onClose: (createdPending?: boolean) => void;
  onSentSuccess: (executed: ApprovalItem) => void;
}) {
  const { open, accounts, initialValues, onClose, onSentSuccess } = props;
  const connectedAccounts = useMemo(
    () => accounts.filter((a) => a.connection_status === "connected"),
    [accounts]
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
  const createLockRef = useRef(false);
  const idempotencyRef = useRef<{ fingerprint: string; key: string } | null>(
    null
  );

  useEffect(() => {
    if (!open) {
      draftGateRef.current.next();
      createLockRef.current = false;
      setDrafting(false);
      setCreatingApproval(false);
      setPendingApproval(null);
      setError(null);
      setDraftHint(null);
      return;
    }
    setAccountId(pickSenderAccount(connectedAccounts, initialValues?.accountId));
    setToInput(initialValues?.to ?? "");
    setCcInput(initialValues?.cc ?? "");
    setSubject(initialValues?.subject ?? "");
    setBodyText(initialValues?.bodyText ?? "");
    setDraftInstruction("");
    setPendingApproval(null);
    setError(null);
    setDraftHint(null);
    createLockRef.current = false;
    idempotencyRef.current = null;
  }, [open, initialValues]); // eslint-disable-line react-hooks/exhaustive-deps

  // 若 accounts 异步加载晚于弹窗打开，自动补齐首个已连接邮箱
  useEffect(() => {
    if (!open) return;
    if (
      !connectedAccounts.some((a) => a.id === accountId)
    ) {
      setAccountId(pickSenderAccount(connectedAccounts, initialValues?.accountId));
    }
  }, [open, connectedAccounts, accountId, initialValues?.accountId]);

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
    if (creatingApproval || drafting || createLockRef.current) return;
    setError(null);

    const toRecipients = splitRecipientInput(toInput);
    const ccRecipients = splitRecipientInput(ccInput);
    if (!accountId || !connectedAccounts.some((a) => a.id === accountId)) {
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

    createLockRef.current = true;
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
      createLockRef.current = false;
      setCreatingApproval(false);
    }
  }

  if (pendingApproval) {
    return (
      <SendApprovalConfirmModal
        approval={pendingApproval}
        onClose={() => {
          setPendingApproval(null);
          onClose(true);
        }}
        onSent={(executed) => {
          setPendingApproval(null);
          onSentSuccess(executed);
        }}
        onRejected={() => {
          setPendingApproval(null);
          onClose(true);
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
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4 backdrop-blur-md"
    >
      <div className="glass-dialog flex max-h-[92vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl">
        <div className="flex items-center justify-between border-b border-border/50 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <PenSquare className="h-4 w-4 text-primary" />
            <h2 id="compose-mail-title" className="text-sm font-semibold">
              {replyToMessageId ? "回复邮件" : "写新邮件"}
            </h2>
          </div>
          <button
            type="button"
            onClick={() => onClose(false)}
            className="rounded-lg p-1 text-muted-foreground hover:text-foreground"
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
                className="glass-alert-err rounded-xl px-3.5 py-2 text-xs"
              >
                {error}
              </div>
            )}
            {draftHint && (
              <div className="glass-alert-ok rounded-xl px-3.5 py-2 text-xs">
                {draftHint}
              </div>
            )}

            {/* 回复模式下展示 AI 辅助拟稿工具栏 */}
            {replyToMessageId && (
              <div className="glass-ai-card space-y-2 rounded-xl p-3">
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
                    maxLength={500}
                    className="text-xs"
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
                <Label htmlFor="compose-account">发件邮箱</Label>
                <select
                  id="compose-account"
                  value={accountId}
                  onChange={(e) => setAccountId(e.target.value)}
                  className="flex h-9 w-full rounded-xl border border-border/80 bg-white/65 px-3 py-1 text-sm shadow-sm backdrop-blur-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring dark:border-white/15 dark:bg-slate-900/55"
                  required
                >
                  {connectedAccounts.length === 0 ? (
                    <option value="">暂无已连接邮箱，请先绑定</option>
                  ) : (
                    connectedAccounts.map((acc) => (
                      <option key={acc.id} value={acc.id}>
                        {acc.display_name ? `${acc.display_name}（${acc.email_address}）` : acc.email_address}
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
                disabled={drafting}
                onChange={(e) => setBodyText(e.target.value)}
                placeholder="在此输入邮件正文内容…"
                className="flex w-full rounded-xl border border-border/80 bg-white/65 px-3 py-2 text-sm shadow-sm backdrop-blur-md placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60 dark:border-white/15 dark:bg-slate-900/55"
              />
            </div>
          </div>

          <div className="flex items-center justify-between border-t border-border/50 px-5 py-3">
            <span className="text-xs text-muted-foreground">
              点击下一步预览邮件并确认发送
            </span>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => onClose(false)}
              >
                取消
              </Button>
              <Button
                type="submit"
                size="sm"
                disabled={
                  creatingApproval || drafting || connectedAccounts.length === 0
                }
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
