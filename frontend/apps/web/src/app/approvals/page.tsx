"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ClipboardCheck,
  PenSquare,
  RefreshCw,
  RotateCcw,
  Send,
  Trash2,
  XCircle,
} from "lucide-react";

import {
  ComposeMailModal,
  SendApprovalConfirmModal,
  type ComposeInitialValues,
} from "@/components/mail/compose-and-confirm";
import { DeleteApprovalConfirmModal } from "@/components/mail/delete-approval-modal";
import { ThemeToggle } from "@/components/theme-toggle";
import { UserMenu } from "@/components/user-menu";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  ApiClientError,
  apiClient,
  type ApprovalItem,
  type EmailAccountItem,
  type ReconcileResolution,
} from "@/lib/api-client";
import { formatMailDate, LatestRequestGate } from "@/lib/format";

const STATUS_TABS = [
  { key: "", label: "全部记录" },
  { key: "pending", label: "待人工确认" },
  { key: "needs_reconciliation", label: "待人工核对" },
  { key: "executed", label: "已执行" },
  { key: "rejected", label: "已驳回" },
  { key: "failed", label: "执行失败" },
] as const;

function formatExecutionStage(stage?: string): string {
  switch (stage) {
    case "claimed":
      return "已抢占执行锁（尚未发起外部协议请求）";
    case "remote_io_started":
      return "外部邮箱操作结果待确认";
    case "remote_partial":
      return "已确认部分远端垃圾箱操作";
    case "local_cleanup":
      return "本地墓碑与数据清理阶段";
    case "completed":
      return "全部阶段已完成";
    case "failed":
      return "执行异常终止";
    default:
      return stage || "未知阶段";
  }
}

function renderStatusBadge(status: string, actionType: string) {
  const isDelete = actionType === "delete_mail";
  switch (status) {
    case "pending":
      return <Badge variant="warning">待确认</Badge>;
    case "approved":
      return <Badge variant="default">{isDelete ? "删除中" : "发送中"}</Badge>;
    case "needs_reconciliation":
      return <Badge variant="warning">待人工核对</Badge>;
    case "executed":
      return <Badge variant="success">{isDelete ? "已删除" : "已发送"}</Badge>;
    case "rejected":
      return <Badge variant="secondary">已驳回</Badge>;
    case "failed":
      return (
        <Badge variant="destructive">
          {isDelete ? "删除失败" : "发送失败"}
        </Badge>
      );
    default:
      return <Badge variant="outline">{status}</Badge>;
  }
}

function renderActionBadge(actionType: string) {
  if (actionType === "delete_mail") {
    return (
      <Badge variant="destructive" className="gap-1">
        <Trash2 className="h-3 w-3" />
        永久删信
      </Badge>
    );
  }
  return (
    <Badge variant="outline" className="gap-1">
      <Send className="h-3 w-3" />
      外发邮件
    </Badge>
  );
}

export default function ApprovalsAuditPage() {
  const router = useRouter();
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [items, setItems] = useState<ApprovalItem[]>([]);
  const [accounts, setAccounts] = useState<EmailAccountItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [rejectingId, setRejectingId] = useState<string | null>(null);
  const [reconcilingId, setReconcilingId] = useState<string | null>(null);
  const [reconcileDraft, setReconcileDraft] = useState<{
    approvalId: string;
    resolution: ReconcileResolution;
    note: string;
    expectedUpdatedAt: string;
  } | null>(null);
  const [activeSendConfirm, setActiveSendConfirm] =
    useState<ApprovalItem | null>(null);
  const [activeDeleteConfirm, setActiveDeleteConfirm] =
    useState<ApprovalItem | null>(null);
  const [composeOpen, setComposeOpen] = useState(false);
  const [composeInitial, setComposeInitial] =
    useState<ComposeInitialValues | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadGateRef = useRef(new LatestRequestGate());

  const loadData = useCallback(async () => {
    const ticket = loadGateRef.current.next();
    setLoading(true);
    setError(null);
    try {
      const [approvals, accs] = await Promise.all([
        apiClient.listApprovals(statusFilter || undefined, 50),
        apiClient.listAccounts(),
      ]);
      if (loadGateRef.current.isLatest(ticket)) {
        setItems(approvals);
        setAccounts(accs);
      }
    } catch (err) {
      if (loadGateRef.current.isLatest(ticket)) {
        setError(err instanceof Error ? err.message : "加载审批记录失败");
      }
    } finally {
      if (loadGateRef.current.isLatest(ticket)) {
        setLoading(false);
      }
    }
  }, [statusFilter]);

  useEffect(() => {
    if (!apiClient.session.getAccessToken()) {
      router.replace("/login");
      return;
    }
    void loadData();
  }, [router, loadData]);

  async function handleQuickReject(approvalId: string) {
    if (rejectingId) return;
    setRejectingId(approvalId);
    setError(null);
    setNotice(null);
    try {
      await apiClient.rejectApproval(approvalId);
      setNotice("审批单已驳回，未触发任何发信或删信操作。");
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "驳回审批单失败");
    } finally {
      setRejectingId(null);
    }
  }

  async function handleConfirmReconcile() {
    if (!reconcileDraft || reconcilingId) return;
    setReconcilingId(reconcileDraft.approvalId);
    setError(null);
    setNotice(null);
    try {
      await apiClient.reconcileApproval(reconcileDraft.approvalId, {
        resolution: reconcileDraft.resolution,
        note: reconcileDraft.note,
        expected_updated_at: reconcileDraft.expectedUpdatedAt,
      });
      setNotice(
        reconcileDraft.resolution === "mark_executed"
          ? "已人工核对并将审批单结案为“已执行”（未触发任何重复发信或远端操作）。"
          : "已人工核对并将审批单结案为“执行失败”，如需补发可重新编辑创建新审批单。"
      );
      setReconcileDraft(null);
      await loadData();
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) {
        setReconcileDraft(null);
        await loadData();
      }
      setError(err instanceof Error ? err.message : "人工核对结案失败");
    } finally {
      setReconcilingId(null);
    }
  }

  function formatRecipientForInput(raw: string): string {
    const trimmed = raw.trim();
    const m = trimmed.match(/^(.*?)<([^<>\s@]+@[^<>\s@]+)>\s*$/);
    if (m && m[1].includes(",") && !m[1].trim().startsWith('"')) {
      return `"${m[1].trim()}" <${m[2].trim()}>`;
    }
    return trimmed;
  }

  function handleRetryCompose(item: ApprovalItem) {
    const p = item.payload || {};
    setComposeInitial({
      accountId: p.account_id,
      replyToMessageId: p.reply_to_message_id ?? null,
      to: (p.to_recipients || []).map(formatRecipientForInput).join(", "),
      cc: (p.cc_recipients || []).map(formatRecipientForInput).join(", "),
      subject: p.subject || "",
      bodyText: p.body_text || "",
    });
    setComposeOpen(true);
  }

  return (
    <div className="min-h-screen p-4 sm:p-6">
      <div className="mx-auto max-w-5xl space-y-5">
        <header className="glass-island flex flex-wrap items-center justify-between gap-3 rounded-2xl px-4 py-3 sm:px-5">
          <div className="flex items-center gap-3">
            <Link href="/">
              <Button variant="outline" size="sm">
                <ArrowLeft className="h-4 w-4" />
                返回收件箱
              </Button>
            </Link>
            <div>
              <h1 className="text-base font-semibold leading-none">
                高危操作审批与审计中心
              </h1>
              <p className="mt-1 text-xs text-muted-foreground">
                所有外发邮件与永久删除操作均须经人工二次确认，完整记录状态流转与幂等执行轨迹
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <ThemeToggle />
            <Button
              variant="outline"
              size="sm"
              disabled={loading}
              onClick={() => void loadData()}
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`}
              />
              刷新
            </Button>
            <Button
              size="sm"
              onClick={() => {
                setComposeInitial(null);
                setComposeOpen(true);
              }}
            >
              <PenSquare className="h-3.5 w-3.5" />
              写新邮件
            </Button>
            <UserMenu />
          </div>
        </header>

        <main className="space-y-5">
          {notice && (
            <div className="glass-alert-ok rounded-2xl px-4 py-2.5 text-xs backdrop-blur-md">
              {notice}
            </div>
          )}
          {error && (
            <div
              role="alert"
              className="glass-alert-err rounded-2xl px-4 py-2.5 text-xs backdrop-blur-md"
            >
              {error}
            </div>
          )}

          <div className="flex flex-wrap gap-1.5">
            {STATUS_TABS.map((tab) => (
              <Button
                key={tab.key}
                size="sm"
                variant={statusFilter === tab.key ? "default" : "outline"}
                onClick={() => setStatusFilter(tab.key)}
              >
                {tab.label}
              </Button>
            ))}
          </div>

          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="flex items-center gap-2 text-base">
                <ClipboardCheck className="h-4 w-4 text-primary" />
                审批记录（{items.length} 条）
              </CardTitle>
              <CardDescription>
                支持外发邮件与永久删信双类型审批审计；待确认记录点击核对按钮将弹出二次确认窗。
              </CardDescription>
            </CardHeader>
            <CardContent>
              {loading ? (
                <p className="py-8 text-center text-sm text-muted-foreground">
                  正在读取审批审计记录…
                </p>
              ) : items.length === 0 ? (
                <p className="py-10 text-center text-sm text-muted-foreground">
                  暂无符合筛选条件的审批记录
                </p>
              ) : (
                <div className="divide-y">
                  {items.map((item) => {
                    const p = item.payload || {};
                    const isDelete = item.action_type === "delete_mail";
                    const delMsgs = p.messages || [];
                    const toText = (p.to_recipients || []).join(", ");
                    const completedBatches =
                      p.execution?.completed_remote_batches || [];
                    const totalBatchMoved = completedBatches.reduce(
                      (acc, b) => acc + (b.moved_count || 0),
                      0
                    );
                    const isReconcilingThis =
                      reconcileDraft?.approvalId === item.id;

                    return (
                      <div
                        key={item.id}
                        className="flex flex-col justify-between gap-3 py-4 sm:flex-row sm:items-start"
                      >
                        <div className="min-w-0 flex-1 space-y-1.5">
                          <div className="flex flex-wrap items-center gap-2">
                            {renderActionBadge(item.action_type)}
                            {renderStatusBadge(item.status, item.action_type)}
                            <span className="break-words text-sm font-medium">
                              {isDelete
                                ? `永久删除 ${delMsgs.length || p.message_ids?.length || 0} 封邮件`
                                : p.subject || "(无主题)"}
                            </span>
                            <span className="text-xs text-muted-foreground">
                              创建于 {formatMailDate(item.created_at)}
                            </span>
                            {item.executed_at && (
                              <span className="text-xs text-emerald-700 dark:text-emerald-300">
                                · {isDelete ? "删除于" : "发送于"}{" "}
                                {formatMailDate(item.executed_at)}
                              </span>
                            )}
                          </div>

                          {isDelete ? (
                            <div className="space-y-1 text-xs text-muted-foreground">
                              <div className="flex flex-wrap items-center gap-2">
                                <Badge
                                  variant={
                                    p.sync_remote_trash
                                      ? "warning"
                                      : "secondary"
                                  }
                                >
                                  {p.sync_remote_trash
                                    ? "同步移入远端垃圾箱"
                                    : "仅清理本地"}
                                </Badge>
                                {item.status === "executed" && (
                                  <>
                                    <span>
                                      已清除 {p.deleted_count ?? 0} 封记录，清理无引用文件{" "}
                                      {p.purged_files_count ?? 0} 个
                                    </span>
                                    {(p.pending_purge_files_count ?? 0) > 0 && (
                                      <Badge variant="warning" className="gap-1">
                                        <AlertTriangle className="h-3 w-3" />
                                        待重试清理 {p.pending_purge_files_count} 个
                                      </Badge>
                                    )}
                                  </>
                                )}
                              </div>
                              {delMsgs.length > 0 && (
                                <ul className="list-disc space-y-0.5 pl-4">
                                  {delMsgs.slice(0, 3).map((m) => (
                                    <li key={m.id} className="truncate">
                                      <span className="text-foreground">
                                        {m.subject || "(无主题)"}
                                      </span>{" "}
                                      — {m.sender || "-"}
                                    </li>
                                  ))}
                                  {delMsgs.length > 3 && (
                                    <li>
                                      …… 以及其余 {delMsgs.length - 3} 封邮件
                                    </li>
                                  )}
                                </ul>
                              )}
                            </div>
                          ) : (
                            <>
                              <p className="break-all text-xs text-muted-foreground">
                                <strong className="text-foreground">
                                  发件：
                                </strong>
                                {p.account_email || "-"} ·{" "}
                                <strong className="text-foreground">
                                  收件：
                                </strong>
                                {toText || "-"}
                              </p>
                              <p className="line-clamp-2 text-xs text-muted-foreground">
                                {p.body_text || "(空正文)"}
                              </p>
                            </>
                          )}

                          {item.status === "needs_reconciliation" && (
                            <div className="rounded-xl border border-amber-300/80 bg-amber-50/80 p-3 text-xs text-amber-900 dark:border-amber-400/30 dark:bg-amber-500/10 dark:text-amber-200">
                              <p className="flex items-center gap-1.5 font-medium">
                                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                                请核实邮箱服务商记录后人工结案
                              </p>
                              <p className="mt-1">
                                中断阶段：{formatExecutionStage(p.execution?.stage)}
                              </p>
                              <p className="mt-0.5">
                                {isDelete
                                  ? "请登录对应邮箱，检查「已删除 / 垃圾箱」及原文件夹，并核对本地邮件状态。"
                                  : "请登录发件邮箱，检查「已发送」中是否有此邮件。核实后再结案。"}
                              </p>
                              {p.execution?.gmail_trash_in_flight && (
                                <p className="mt-0.5">还有一封 Gmail 邮件的远端结果待确认。</p>
                              )}
                            </div>
                          )}

                          {completedBatches.length > 0 &&
                            (item.status === "needs_reconciliation" ||
                              item.status === "failed" ||
                              p.execution?.gmail_receipt_after_resolution) && (
                              <div className="rounded-xl border border-border/70 bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                                <p className="font-medium text-foreground">
                                  已完成远端移入垃圾箱批次（累计{" "}
                                  {p.remote_trashed_count ?? totalBatchMoved} 封）：
                                </p>
                                {p.execution?.gmail_receipt_after_resolution && !p.execution.gmail_trash_rejected && (
                                  <p>结案后收到 Gmail 回执，已补记到下方结果。</p>
                                )}
                                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                                  {completedBatches.map((batch, idx) => (
                                    <li
                                      key={`${batch.account_id}-${batch.folder_remote_id}-${idx}`}
                                    >
                                      {batch.gmail_ids
                                        ? `Gmail 已确认 ${batch.gmail_ids.length} 封，其中移入垃圾箱 ${batch.moved_count} 封`
                                        : `${batch.folder_remote_id} 已移入 ${batch.moved_count} 封（UIDVALIDITY ${batch.uid_validity}）`}
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            )}

                          {p.execution?.gmail_trash_rejected && (
                            <p className="text-xs text-muted-foreground">
                              {p.execution.gmail_receipt_after_resolution
                                ? "结案后收到 Gmail 回执，确认最后一次移信请求被拒绝。"
                                : "Gmail 已拒绝最后一次移信请求。"}
                            </p>
                          )}

                          {p.error_code && item.status === "failed" && (
                            <p className="text-xs text-rose-600 dark:text-rose-400">
                              错误标识：{p.error_code}
                            </p>
                          )}

                          {p.reconciled_at && (
                            <p className="text-xs text-muted-foreground">
                              人工核对结案于 {formatMailDate(p.reconciled_at)}
                              {p.reconcile_note ? ` · 备注：${p.reconcile_note}` : ""}
                            </p>
                          )}

                          {isReconcilingThis && reconcileDraft && (
                            <div className="mt-2 space-y-2 rounded-xl border border-border/80 bg-background/85 p-3 text-xs shadow-sm">
                              <p className="font-medium text-foreground">
                                {reconcileDraft.resolution === "mark_executed"
                                  ? isDelete
                                    ? "二次确认：您已核实远端垃圾箱/邮件状态，确认将该删信审批单标记为「已执行」？"
                                    : "是否标记为「已执行」？请确认发件邮箱的「已发送」里有此邮件。"
                                  : isDelete
                                    ? "二次确认：您已核实远端与本地状态，确认将该删信审批单标记为「执行失败」？"
                                    : "是否标记为「执行失败」？请确认发件邮箱的「已发送」里没有此邮件。"}
                              </p>
                              <Input
                                value={reconcileDraft.note}
                                onChange={(e) =>
                                  setReconcileDraft((prev) =>
                                    prev
                                      ? { ...prev, note: e.target.value }
                                      : null
                                  )
                                }
                                maxLength={500}
                                placeholder="可选：填写人工核对备注"
                                className="h-8 text-xs"
                              />
                              <div className="flex items-center gap-2">
                                <Button
                                  size="sm"
                                  variant={
                                    reconcileDraft.resolution === "mark_executed"
                                      ? "default"
                                      : "destructive"
                                  }
                                  disabled={reconcilingId === item.id}
                                  onClick={() => void handleConfirmReconcile()}
                                >
                                  {reconcilingId === item.id
                                    ? "提交中…"
                                    : "确认人工结案"}
                                </Button>
                                <Button
                                  size="sm"
                                  variant="outline"
                                  disabled={reconcilingId === item.id}
                                  onClick={() => setReconcileDraft(null)}
                                >
                                  取消
                                </Button>
                              </div>
                            </div>
                          )}
                        </div>

                        <div className="flex shrink-0 flex-wrap items-center gap-2">
                          {item.status === "pending" && (
                            <>
                              <Button
                                size="sm"
                                variant={isDelete ? "destructive" : "default"}
                                onClick={() =>
                                  isDelete
                                    ? setActiveDeleteConfirm(item)
                                    : setActiveSendConfirm(item)
                                }
                              >
                                {isDelete ? (
                                  <Trash2 className="h-3.5 w-3.5" />
                                ) : (
                                  <CheckCircle2 className="h-3.5 w-3.5" />
                                )}
                                {isDelete
                                  ? "核对并确认删除"
                                  : "核对并确认发送"}
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                disabled={rejectingId === item.id}
                                onClick={() => void handleQuickReject(item.id)}
                              >
                                <XCircle className="h-3.5 w-3.5" />
                                {rejectingId === item.id ? "驳回中…" : "驳回"}
                              </Button>
                            </>
                          )}
                          {item.status === "needs_reconciliation" && (
                            <>
                              <Button
                                size="sm"
                                variant="default"
                                disabled={reconcilingId === item.id}
                                onClick={() =>
                                  setReconcileDraft({
                                    approvalId: item.id,
                                    resolution: "mark_executed",
                                    note: "",
                                    expectedUpdatedAt: item.updated_at,
                                  })
                                }
                              >
                                <CheckCircle2 className="h-3.5 w-3.5" />
                                核实已执行
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                disabled={reconcilingId === item.id}
                                onClick={() =>
                                  setReconcileDraft({
                                    approvalId: item.id,
                                    resolution: "mark_failed",
                                    note: "",
                                    expectedUpdatedAt: item.updated_at,
                                  })
                                }
                              >
                                <XCircle className="h-3.5 w-3.5" />
                                标记为失败
                              </Button>
                            </>
                          )}
                          {!isDelete &&
                            (item.status === "failed" ||
                              item.status === "rejected") && (
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => handleRetryCompose(item)}
                              >
                                <RotateCcw className="h-3.5 w-3.5" />
                                重新编辑再发
                              </Button>
                            )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </CardContent>
          </Card>
        </main>
      </div>

      <SendApprovalConfirmModal
        approval={activeSendConfirm}
        onClose={(statusMutated) => {
          setActiveSendConfirm(null);
          if (statusMutated) {
            void loadData();
          }
        }}
        onSent={(executed) => {
          setActiveSendConfirm(null);
          setNotice(
            `已确认并成功发送至 ${(executed.payload.to_recipients || []).join(", ")}`
          );
          void loadData();
        }}
        onRejected={() => {
          setActiveSendConfirm(null);
          setNotice("审批单已取消并标记为驳回。");
          void loadData();
        }}
        onBackToEdit={(oldApproval) => {
          setActiveSendConfirm(null);
          handleRetryCompose(oldApproval);
          void loadData();
        }}
      />

      <DeleteApprovalConfirmModal
        open={activeDeleteConfirm !== null}
        existingApproval={activeDeleteConfirm}
        onClose={(statusMutated) => {
          setActiveDeleteConfirm(null);
          if (statusMutated) {
            void loadData();
          }
        }}
        onDeleted={(executed) => {
          setActiveDeleteConfirm(null);
          setNotice(
            `已通过人工确认永久删除 ${executed.payload.deleted_count ?? 0} 封邮件并写入防复活墓碑。`
          );
          void loadData();
        }}
        onRejected={() => {
          setActiveDeleteConfirm(null);
          setNotice("永久删除审批单已取消并标记为驳回，邮件未被删除。");
          void loadData();
        }}
      />

      <ComposeMailModal
        open={composeOpen}
        accounts={accounts}
        initialValues={composeInitial}
        onClose={(createdPending) => {
          setComposeOpen(false);
          if (createdPending) {
            void loadData();
          }
        }}
        onSentSuccess={(executed) => {
          setComposeOpen(false);
          setNotice(
            `邮件已通过人工二次确认并成功发送（收件人：${(executed.payload.to_recipients || []).join(", ")}）`
          );
          void loadData();
        }}
      />
    </div>
  );
}
