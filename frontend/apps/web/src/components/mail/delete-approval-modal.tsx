"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, ShieldAlert, Trash2, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  apiClient,
  type ApprovalItem,
  type DeleteMailApprovalMessageSummary,
} from "@/lib/api-client";
import { formatMailDate } from "@/lib/format";

export interface DeleteTargetPreview {
  id: string;
  subject: string;
  sender: string;
  received_at: string;
}

function makeClientIdempotencyKey(): string {
  if (
    typeof crypto !== "undefined" &&
    typeof crypto.randomUUID === "function"
  ) {
    return `delete-mail-${crypto.randomUUID()}`;
  }
  return `delete-mail-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/**
 * 永久删除邮件人工二次确认弹窗：
 * 1. 从收件箱/回收站进入时，先展示待删清单并允许勾选「同时移入远端垃圾箱」，点击后生成 pending 审批单；
 * 2. 进入人工二次确认阶段（或从 /approvals 页直接接管已有 pending 审批单）后，确认才触发物理删除与墓碑落库。
 */
export function DeleteApprovalConfirmModal({
  open,
  targetMessages,
  existingApproval,
  onClose,
  onDeleted,
  onRejected,
}: {
  open: boolean;
  targetMessages?: DeleteTargetPreview[];
  existingApproval?: ApprovalItem | null;
  onClose: (statusMutated: boolean) => void;
  onDeleted: (executed: ApprovalItem) => void;
  onRejected: (rejected: ApprovalItem) => void;
}) {
  const [syncRemoteTrash, setSyncRemoteTrash] = useState(false);
  const [approval, setApproval] = useState<ApprovalItem | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusMutated, setStatusMutated] = useState(false);

  useEffect(() => {
    if (!open) return;
    setSyncRemoteTrash(false);
    setApproval(existingApproval ?? null);
    setSubmitting(false);
    setRejecting(false);
    setError(null);
    setStatusMutated(false);
  }, [open, existingApproval]);

  if (!open) return null;

  const isPendingConfirm = approval !== null;
  const previewList: DeleteMailApprovalMessageSummary[] = isPendingConfirm
    ? approval.payload.messages || []
    : (targetMessages || []).map((m) => ({
        id: m.id,
        subject: m.subject,
        sender: m.sender,
        received_at: m.received_at,
      }));
  const isTerminalFailed = approval?.status === "failed";
  const needsReconciliation = approval?.status === "needs_reconciliation";
  const remoteFlag = isPendingConfirm
    ? Boolean(approval.payload.sync_remote_trash)
    : syncRemoteTrash;

  async function handleCreateApproval() {
    if (!targetMessages || targetMessages.length === 0 || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const created = await apiClient.createDeleteMailApproval({
        idempotency_key: makeClientIdempotencyKey(),
        message_ids: targetMessages.map((m) => m.id),
        sync_remote_trash: syncRemoteTrash,
      });
      setApproval(created);
      setStatusMutated(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建删除审批单失败");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleApproveDelete() {
    if (approval?.status !== "pending" || submitting || rejecting) return;
    setSubmitting(true);
    setError(null);
    try {
      const executed = await apiClient.approveApproval(approval.id);
      setApproval(executed);
      setStatusMutated(true);
      onDeleted(executed);
    } catch (err) {
      // 同步拉取审批单最新状态（如远端删信失败转为 failed 终态），防止再次点击触发 409 死锁
      try {
        const latest = await apiClient.getApproval(approval.id);
        setApproval(latest);
        if (latest.status !== "pending") {
          setStatusMutated(true);
        }
      } catch {
        // 忽略二次拉取异常
      }
      setError(err instanceof Error ? err.message : "执行永久删除失败");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleReject() {
    if (approval?.status !== "pending" || submitting || rejecting) return;
    setRejecting(true);
    setError(null);
    try {
      const rejected = await apiClient.rejectApproval(approval.id);
      setApproval(rejected);
      setStatusMutated(true);
      onRejected(rejected);
    } catch (err) {
      setError(err instanceof Error ? err.message : "驳回审批单失败");
    } finally {
      setRejecting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/55 p-4 backdrop-blur-md"
      role="dialog"
      aria-modal="true"
      aria-labelledby="delete-approval-modal-title"
    >
      <div className="glass-modal w-full max-w-xl overflow-hidden rounded-3xl">
        <div className="flex items-start justify-between gap-3 border-b border-rose-500/20 bg-rose-500/10 px-5 py-4">
          <div className="flex items-start gap-2.5">
            <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-rose-600 dark:text-rose-400" />
            <div>
              <h2
                id="delete-approval-modal-title"
                className="text-base font-semibold text-rose-950 dark:text-rose-100"
              >
                {isPendingConfirm
                  ? "人工二次确认：永久删除邮件"
                  : "发起永久删除审批"}
              </h2>
              <p className="mt-0.5 text-xs text-rose-800/80 dark:text-rose-200/80">
                {isPendingConfirm
                  ? "高危不可逆操作：确认后将永久清除本地邮件记录、写入防复活墓碑并清理无引用磁盘文件。"
                  : "遵循安全红线，永久删除须先生成审批单并经人工二次确认，未确认绝不删库或删盘。"}
              </p>
            </div>
          </div>
          <Button
            variant="ghost"
            size="icon"
            disabled={submitting || rejecting}
            onClick={() => onClose(statusMutated)}
            aria-label="关闭窗口"
          >
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="space-y-4 px-5 py-4 text-sm">
          {error && (
            <div
              role="alert"
              className="glass-alert-err flex items-start gap-2 rounded-2xl px-3 py-2 text-xs"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
            <span>
              待永久删除邮件共{" "}
              <strong className="text-foreground">{previewList.length}</strong>{" "}
              封
            </span>
            <div className="flex items-center gap-1.5">
              {isPendingConfirm && (
                <Badge variant="outline">
                  审批单 #{approval.id.slice(0, 8)}
                </Badge>
              )}
              <Badge variant={remoteFlag ? "warning" : "secondary"}>
                {remoteFlag ? "同步移入远端垃圾箱" : "仅清理本地（不动远端）"}
              </Badge>
            </div>
          </div>

          <div className="max-h-56 divide-y divide-border/50 overflow-y-auto rounded-2xl border border-border/60 bg-background/50">
            {previewList.map((item) => (
              <div key={item.id} className="space-y-0.5 px-3.5 py-2.5 text-xs">
                <p className="truncate font-medium text-foreground">
                  {item.subject || "(无主题)"}
                </p>
                <p className="flex items-center justify-between gap-2 text-muted-foreground">
                  <span className="truncate">{item.sender || "-"}</span>
                  {item.received_at && (
                    <span className="shrink-0">
                      {formatMailDate(item.received_at)}
                    </span>
                  )}
                </p>
              </div>
            ))}
          </div>

          {!isPendingConfirm && (
            <label className="flex cursor-pointer items-start gap-2.5 rounded-2xl border border-border/60 bg-background/40 px-3.5 py-2.5 text-xs">
              <input
                type="checkbox"
                className="mt-0.5 h-4 w-4 rounded border-border"
                checked={syncRemoteTrash}
                onChange={(e) => setSyncRemoteTrash(e.target.checked)}
                disabled={submitting}
              />
              <span className="leading-relaxed text-muted-foreground">
                <strong className="text-foreground">
                  同时移入远端邮箱垃圾箱（可选）
                </strong>
                <br />
                勾选后将在审批确认时调用邮箱协议将原邮件移至远端“已删除/Trash”；若远端失败将中止删除并保留本地数据。
              </span>
            </label>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 bg-muted/20 px-5 py-3.5">
          {!isPendingConfirm ? (
            <>
              <Button
                variant="outline"
                size="sm"
                disabled={submitting}
                onClick={() => onClose(statusMutated)}
              >
                取消
              </Button>
              <Button
                variant="destructive"
                size="sm"
                disabled={submitting || previewList.length === 0}
                onClick={() => void handleCreateApproval()}
              >
                <Trash2 className="h-3.5 w-3.5" />
                {submitting ? "正在生成审批单…" : "下一步：核对并确认删除"}
              </Button>
            </>
          ) : needsReconciliation ? (
            <>
              <span className="text-xs text-muted-foreground">
                请核对邮箱与本地邮件状态，然后前往审批记录结案。
              </span>
              <Button size="sm" variant="outline" onClick={() => onClose(statusMutated)}>
                关闭
              </Button>
            </>
          ) : isTerminalFailed ? (
            <>
              <span className="text-xs text-rose-600 dark:text-rose-400">
                当前审批单已进入失败终态，本地邮件已保留。
              </span>
              <div className="flex items-center gap-2">
                {targetMessages && targetMessages.length > 0 && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      setApproval(null);
                      setError(null);
                    }}
                  >
                    重新发起审批
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => onClose(statusMutated)}
                >
                  关闭
                </Button>
              </div>
            </>
          ) : (
            <>
              <Button
                variant="outline"
                size="sm"
                disabled={submitting || rejecting || approval.status !== "pending"}
                onClick={() => void handleReject()}
              >
                {rejecting ? "正在驳回…" : "取消并驳回审批"}
              </Button>
              <Button
                variant="destructive"
                size="sm"
                disabled={submitting || rejecting || approval.status !== "pending"}
                onClick={() => void handleApproveDelete()}
              >
                <Trash2 className="h-3.5 w-3.5" />
                {submitting ? "正在执行永久删除…" : "确认永久删除"}
              </Button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
