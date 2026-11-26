"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowLeft,
  CheckCircle2,
  ClipboardCheck,
  PenSquare,
  RefreshCw,
  RotateCcw,
  XCircle,
} from "lucide-react";

import {
  ComposeMailModal,
  SendApprovalConfirmModal,
  type ComposeInitialValues,
} from "@/components/mail/compose-and-confirm";
import { ThemeToggle } from "@/components/theme-toggle";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  apiClient,
  type ApprovalItem,
  type EmailAccountItem,
} from "@/lib/api-client";
import { formatMailDate, LatestRequestGate } from "@/lib/format";

const STATUS_TABS = [
  { key: "", label: "全部记录" },
  { key: "pending", label: "待人工确认" },
  { key: "executed", label: "已发送" },
  { key: "rejected", label: "已驳回" },
  { key: "failed", label: "发送失败" },
] as const;

function renderStatusBadge(status: string) {
  switch (status) {
    case "pending":
      return <Badge variant="warning">待确认</Badge>;
    case "approved":
      return <Badge variant="default">发送中</Badge>;
    case "executed":
      return <Badge variant="success">已发送</Badge>;
    case "rejected":
      return <Badge variant="secondary">已驳回</Badge>;
    case "failed":
      return <Badge variant="destructive">发送失败</Badge>;
    default:
      return <Badge variant="outline">{status}</Badge>;
  }
}

export default function ApprovalsAuditPage() {
  const router = useRouter();
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [items, setItems] = useState<ApprovalItem[]>([]);
  const [accounts, setAccounts] = useState<EmailAccountItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [rejectingId, setRejectingId] = useState<string | null>(null);
  const [activeConfirm, setActiveConfirm] = useState<ApprovalItem | null>(null);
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
      setNotice("审批单已驳回，未触发任何邮件发送。");
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "驳回审批单失败");
    } finally {
      setRejectingId(null);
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
                发信审批与审计中心
              </h1>
              <p className="mt-1 text-xs text-muted-foreground">
                所有外发邮件均须经人工二次确认，完整记录状态流转与幂等执行轨迹
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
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
              待确认记录点击「核对并确认发送」将弹出全文确认窗；失败记录可带入草稿重新发起审批。
            </CardDescription>
          </CardHeader>
          <CardContent>
            {loading ? (
              <p className="py-8 text-center text-sm text-muted-foreground">
                正在读取审批审计记录…
              </p>
            ) : items.length === 0 ? (
              <p className="py-10 text-center text-sm text-muted-foreground">
                暂无符合筛选条件的发信审批记录
              </p>
            ) : (
              <div className="divide-y">
                {items.map((item) => {
                  const p = item.payload || {};
                  const toText = (p.to_recipients || []).join(", ");
                  return (
                    <div
                      key={item.id}
                      className="flex flex-col justify-between gap-3 py-4 sm:flex-row sm:items-start"
                    >
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-2">
                          {renderStatusBadge(item.status)}
                          <span className="font-medium text-sm break-words">
                            {p.subject || "(无主题)"}
                          </span>
                          <span className="text-xs text-muted-foreground">
                            创建于 {formatMailDate(item.created_at)}
                          </span>
                          {item.executed_at && (
                            <span className="text-xs text-emerald-700 dark:text-emerald-300">
                              · 发送于 {formatMailDate(item.executed_at)}
                            </span>
                          )}
                        </div>

                        <p className="text-xs text-muted-foreground break-all">
                          <strong className="text-foreground">发件：</strong>
                          {p.account_email || "-"} ·{" "}
                          <strong className="text-foreground">收件：</strong>
                          {toText || "-"}
                        </p>

                        <p className="line-clamp-2 text-xs text-muted-foreground">
                          {p.body_text || "(空正文)"}
                        </p>

                        {p.error_code && item.status === "failed" && (
                          <p className="text-xs text-rose-600 dark:text-rose-400">
                            错误标识：{p.error_code}
                          </p>
                        )}
                      </div>

                      <div className="flex shrink-0 items-center gap-2">
                        {item.status === "pending" && (
                          <>
                            <Button
                              size="sm"
                              onClick={() => setActiveConfirm(item)}
                            >
                              <CheckCircle2 className="h-3.5 w-3.5" />
                              核对并确认发送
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
                        {(item.status === "failed" ||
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
        approval={activeConfirm}
        onClose={(statusMutated) => {
          setActiveConfirm(null);
          if (statusMutated) {
            void loadData();
          }
        }}
        onSent={(executed) => {
          setActiveConfirm(null);
          setNotice(
            `已确认并成功发送至 ${(executed.payload.to_recipients || []).join(", ")}`
          );
          void loadData();
        }}
        onRejected={() => {
          setActiveConfirm(null);
          setNotice("审批单已取消并标记为驳回。");
          void loadData();
        }}
        onBackToEdit={(oldApproval) => {
          setActiveConfirm(null);
          handleRetryCompose(oldApproval);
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
