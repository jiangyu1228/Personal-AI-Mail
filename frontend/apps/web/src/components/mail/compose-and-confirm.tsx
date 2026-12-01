"use client";

import { FormEvent, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { DictationControl } from "./dictation-control";
import { createComposeEditor, reduceComposeEditor, prepareSendContent, type ComposeInitialValues } from "@/lib/compose-editor";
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
  splitRecipientInput,
} from "@/lib/format";

export { buildReplySubject, extractReplyAddress, splitRecipientInput };

export type { ComposeInitialValues };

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
  onDraftChange?: (draft: ComposeInitialValues) => void;
  onMinimize?: () => void;
  onClose: (createdPending?: boolean) => void;
  onSentSuccess: (executed: ApprovalItem) => void;
}) {
  return props.open ? <ComposeEditorDialog {...props} /> : null;
}

/** 单次打开使用独立编辑状态，保存快照不会重新初始化。 */
function ComposeEditorDialog(props: Parameters<typeof ComposeMailModal>[0]) {
  const { accounts, initialValues, onClose, onSentSuccess, onDraftChange, onMinimize } = props;
  const connectedAccounts = useMemo(
    () => accounts.filter((a) => a.connection_status === "connected"),
    [accounts]
  );

  const [editor, dispatch] = useReducer(reduceComposeEditor, undefined, () => createComposeEditor(initialValues, pickSenderAccount(connectedAccounts, initialValues?.accountId)));
  const {draft, generation} = editor;
  const {accountId, to: toInput, cc: ccInput, subject, bodyText, assistantInstruction: draftInstruction, replyToMessageId} = draft;
  const drafting = generation.status === "pending";
  const bodyRef = useRef<HTMLTextAreaElement>(null);
  const instructionRef = useRef<HTMLInputElement>(null);
  const [creatingApproval, setCreatingApproval] = useState(false);
  const [pendingApproval, setPendingApproval] = useState<ApprovalItem | null>(
    null
  );
  const [error, setError] = useState<string | null>(null);
  const draftHint = "message" in generation ? generation.message : undefined;
  const createLockRef = useRef(false);
  const idempotencyRef = useRef<{ fingerprint: string; key: string } | null>(
    null
  );

  useEffect(() => { onDraftChange?.(draft); }, [draft, onDraftChange]);
  useEffect(() => {
    if (!accountId && !replyToMessageId && connectedAccounts.length) dispatch({type:"edit", changes:{accountId: connectedAccounts[0].id}});
  }, [accountId, replyToMessageId, connectedAccounts]);
  useEffect(() => {
    if (generation.status !== "pending") return;
    const controller = new AbortController();
    const request = generation.request;
    apiClient.composeDraft(request, controller.signal).then(result => {
      if (!controller.signal.aborted) dispatch({type:"generated", request, result});
    }).catch(reason => {
      if (!controller.signal.aborted) dispatch({type:"failed", request, message: reason instanceof Error ? reason.message : "生成失败"});
    });
    return () => controller.abort();
  }, [generation]);

  async function handleSubmitForApproval(e: FormEvent) {
    e.preventDefault();
    if (creatingApproval || drafting || createLockRef.current) return;
    setError(null);

    if (!connectedAccounts.some(account => account.id === accountId)) { setError("请选择已连接的发件邮箱"); return; }
    let content;
    try { content = prepareSendContent(draft); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "请检查收件人"); return; }
    const {toRecipients, ccRecipients} = content;
    const fp = JSON.stringify(content);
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
            {onMinimize && <Button type="button" size="sm" variant="ghost" disabled={creatingApproval} onClick={onMinimize}>暂存并收起</Button>}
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

            <div className="glass-ai-card space-y-2 rounded-xl p-3">
              <Label htmlFor="draft-request">拟稿或修改要求</Label>
              <Input id="draft-request" ref={instructionRef} value={draftInstruction} maxLength={2000} onChange={event => dispatch({type:"edit", changes:{assistantInstruction:event.target.value}})} />
              <DictationControl targetRef={instructionRef} value={draftInstruction} onChange={text => dispatch({type:"edit",changes:{assistantInstruction:text}})} />
              <select aria-label="草稿语言" value={draft.assistantLanguage ?? ""} onChange={event => dispatch({type:"edit",changes:{assistantLanguage:event.target.value as typeof draft.assistantLanguage || undefined}})}><option value="">按要求选择语言</option><option value="zh-CN">中文</option><option value="en-US">English</option></select>
              <Button type="button" size="sm" disabled={drafting || !accountId || (!replyToMessageId && !draftInstruction.trim())} onClick={() => dispatch({type:"generate"})}><Sparkles />{drafting ? "正在拟稿…" : "生成候选稿"}</Button>
              {generation.status === "candidate" && <section aria-label="候选稿"><strong>{generation.result.subject}</strong><p className="whitespace-pre-wrap">{generation.result.body_text}</p><Button type="button" onClick={() => dispatch({type:"adopt"})}>采用候选稿</Button><Button type="button" variant="outline" onClick={() => dispatch({type:"discard"})}>放弃候选稿</Button></section>}
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label htmlFor="compose-account">发件邮箱</Label>
                <select
                  id="compose-account"
                  disabled={Boolean(replyToMessageId)}
                  value={accountId}
                  onChange={(e) => dispatch({type:"edit",changes:{accountId:e.target.value}})}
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
                  onChange={(e) => dispatch({type:"edit",changes:{to:e.target.value}})}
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
                  onChange={(e) => dispatch({type:"edit",changes:{cc:e.target.value}})}
                  placeholder="cc@example.com"
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="compose-subject">邮件主题</Label>
                <Input
                  id="compose-subject"
                  value={subject}
                  onChange={(e) => dispatch({type:"edit",changes:{subject:e.target.value}})}
                  placeholder="请输入邮件主题"
                  maxLength={500}
                />
              </div>
            </div>

            <div className="space-y-1">
              <Label htmlFor="compose-body">邮件纯文本正文</Label>
              <DictationControl targetRef={bodyRef} value={bodyText} onChange={text => dispatch({type:"edit",changes:{bodyText:text}})} />
              <textarea
                id="compose-body"
                rows={9}
                value={bodyText}
                ref={bodyRef}
                onChange={(e) => dispatch({type:"edit",changes:{bodyText:e.target.value}})}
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
