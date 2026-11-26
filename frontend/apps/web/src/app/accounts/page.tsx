"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowLeft,
  CheckCircle2,
  KeyRound,
  RefreshCw,
  ShieldAlert,
  Unplug,
} from "lucide-react";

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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  apiClient,
  type EmailAccountItem,
  type SyncRunItem,
} from "@/lib/api-client";
import { formatMailDate, isTerminalSyncStatus } from "@/lib/format";

export default function AccountsPage() {
  const router = useRouter();
  const [accounts, setAccounts] = useState<EmailAccountItem[]>([]);
  const [loading, setLoading] = useState(true);

  const [emailAddress, setEmailAddress] = useState("");
  const [authCode, setAuthCode] = useState("");
  const [syncMonths, setSyncMonths] = useState(3);
  const [aiEnabled, setAiEnabled] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  const [feedback, setFeedback] = useState<{
    type: "ok" | "err";
    text: string;
  } | null>(null);
  const [activeRun, setActiveRun] = useState<SyncRunItem | null>(null);

  const loadAccounts = useCallback(async () => {
    try {
      const list = await apiClient.listAccounts();
      setAccounts(list);
    } catch {
      // 401 已由 apiClient 自动跳转
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!apiClient.session.getAccessToken()) {
      router.replace("/login");
      return;
    }
    void loadAccounts();
  }, [loadAccounts, router]);

  useEffect(() => {
    if (
      !activeRun ||
      (activeRun.status !== "pending" && activeRun.status !== "running")
    ) {
      return;
    }
    const timer = window.setInterval(async () => {
      try {
        const updated = await apiClient.getSyncRun(activeRun.id);
        setActiveRun(updated);
        if (isTerminalSyncStatus(updated.status)) {
          window.clearInterval(timer);
          void loadAccounts();
        }
      } catch {
        window.clearInterval(timer);
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [activeRun, loadAccounts]);

  async function handleBind(e: FormEvent) {
    e.preventDefault();
    setFeedback(null);
    setSubmitting(true);
    try {
      const created = await apiClient.bindImapAccount({
        email_address: emailAddress,
        auth_code: authCode,
        ai_enabled: aiEnabled,
        sync_months: syncMonths,
      });
      setAuthCode("");
      setEmailAddress("");
      setFeedback({
        type: "ok",
        text: `成功绑定 ${created.email_address}，正在后台启动首次同步…`,
      });
      await loadAccounts();
      const run = await apiClient.triggerSync(created.id, "auto");
      setActiveRun(run);
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "绑定失败，请核对授权码",
      });
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDisconnect(account: EmailAccountItem) {
    setFeedback(null);
    try {
      await apiClient.disconnectAccount(account.id);
      setFeedback({
        type: "ok",
        text: `已断开 ${account.email_address} 并销毁本地加密授权码`,
      });
      await loadAccounts();
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "断开连接失败",
      });
    }
  }

  async function handleManualSync(accountId: string) {
    setFeedback(null);
    try {
      const run = await apiClient.triggerSync(accountId, "auto");
      setActiveRun(run);
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "触发同步失败",
      });
    }
  }

  return (
    <main className="mx-auto max-w-4xl space-y-5 p-4 sm:p-6">
      <div className="glass-island flex flex-wrap items-center justify-between gap-3 rounded-2xl px-4 py-3 sm:px-5">
        <div className="flex items-center gap-3">
          <Link href="/">
            <Button variant="outline" size="sm">
              <ArrowLeft className="h-4 w-4" />
              返回收件箱
            </Button>
          </Link>
          <div>
            <h1 className="text-base font-semibold leading-none">
              QQ 邮箱账号管理
            </h1>
            <p className="mt-1 text-xs text-muted-foreground">
              授权码采用 Fernet 加密存储，全链路零明文回显
            </p>
          </div>
        </div>
        <ThemeToggle showLabel />
      </div>

      <div className="glass-alert-warn flex items-start gap-3 rounded-2xl p-4 text-xs backdrop-blur-md">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-600 dark:text-amber-300" />
        <div className="space-y-1">
          <p className="font-semibold">QQ 邮箱接入前必读：</p>
          <ol className="list-decimal space-y-0.5 pl-4">
            <li>
              前往 QQ 邮箱网页版「设置 → 账户」，开启{" "}
              <strong>IMAP/SMTP 服务</strong> 并生成{" "}
              <strong>16 位授权码</strong>（非 QQ 登录密码）。
            </li>
            <li>
              在同一页面检查「收取选项」，将客户端收取邮件范围改为{" "}
              <strong>全部</strong>（否则服务器默认只返回最近 30 天邮件）。
            </li>
          </ol>
        </div>
      </div>

      {feedback && (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-sm backdrop-blur-md ${
            feedback.type === "ok" ? "glass-alert-ok" : "glass-alert-err"
          }`}
        >
          {feedback.text}
        </div>
      )}

      {activeRun && (
        <Card>
          <CardContent className="flex flex-wrap items-center justify-between gap-2 p-4 text-sm">
            <div className="flex items-center gap-2">
              <RefreshCw
                className={`h-4 w-4 text-primary ${
                  activeRun.status === "running" ||
                  activeRun.status === "pending"
                    ? "animate-spin"
                    : ""
                }`}
              />
              <span>
                同步状态：
                <strong>
                  {activeRun.status === "completed"
                    ? "已完成"
                    : activeRun.status === "failed"
                      ? `失败 (${activeRun.error_code || "未知错误"})`
                      : "同步中…"}
                </strong>
              </span>
            </div>
            <span className="text-xs text-muted-foreground">
              已处理 {activeRun.progress?.processed ?? 0} /{" "}
              {activeRun.progress?.total ?? 0} 封（新入库{" "}
              {activeRun.progress?.saved ?? 0} 封）
            </span>
          </CardContent>
        </Card>
      )}

      <div className="grid gap-6 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">绑定 / 更新 QQ 邮箱</CardTitle>
            <CardDescription>
              验证连通性通过后才会保存加密凭据并初始化文件夹
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form onSubmit={handleBind} className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="qq-email">QQ 邮箱地址</Label>
                <Input
                  id="qq-email"
                  type="email"
                  placeholder="your_number@qq.com"
                  required
                  value={emailAddress}
                  onChange={(e) => setEmailAddress(e.target.value)}
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="qq-auth-code">16 位 IMAP/SMTP 授权码</Label>
                <Input
                  id="qq-auth-code"
                  type="password"
                  placeholder="xxxx xxxx xxxx xxxx"
                  required
                  value={authCode}
                  onChange={(e) => setAuthCode(e.target.value)}
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="sync-months">首次历史邮件回填范围</Label>
                <select
                  id="sync-months"
                  className="flex h-9 w-full rounded-xl border border-border/80 bg-white/65 px-3 py-1 text-sm shadow-sm backdrop-blur-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring dark:border-white/15 dark:bg-slate-900/55"
                  value={syncMonths}
                  onChange={(e) => setSyncMonths(Number(e.target.value))}
                >
                  <option value={1}>最近 1 个月</option>
                  <option value={3}>最近 3 个月（推荐）</option>
                  <option value={6}>最近 6 个月</option>
                </select>
              </div>

              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={aiEnabled}
                  onChange={(e) => setAiEnabled(e.target.checked)}
                  className="h-4 w-4 rounded border-input"
                />
                <span>开启后续 AI 自动分类与摘要（受本地敏感规则保护）</span>
              </label>

              <Button type="submit" className="w-full" disabled={submitting}>
                <KeyRound className="h-4 w-4" />
                {submitting ? "正在连接 imap.qq.com 验证…" : "验证并加密绑定"}
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-base">已绑定账号</CardTitle>
            <CardDescription>
              支持一键手动同步或彻底断开并清除凭据
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {loading ? (
              <p className="text-sm text-muted-foreground">正在加载账号列表…</p>
            ) : accounts.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                当前工作区尚未绑定任何邮箱，请在左侧填写授权码完成绑定。
              </p>
            ) : (
              accounts.map((acc) => {
                const connected = acc.connection_status === "connected";
                return (
                  <div
                    key={acc.id}
                    className="glass-subcard space-y-3 rounded-xl p-3.5 text-sm"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium break-all">
                        {acc.email_address}
                      </span>
                      <Badge variant={connected ? "success" : "secondary"}>
                        {connected ? (
                          <span className="flex items-center gap-1">
                            <CheckCircle2 className="h-3 w-3" /> 已连接
                          </span>
                        ) : (
                          "已断开"
                        )}
                      </Badge>
                    </div>
                    <div className="text-xs text-muted-foreground space-y-0.5">
                      <p>上次同步：{formatMailDate(acc.last_synced_at)}</p>
                      <p>
                        回填起点：{formatMailDate(acc.initial_cutoff_at)}
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {connected && (
                        <>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => void handleManualSync(acc.id)}
                          >
                            <RefreshCw className="h-3.5 w-3.5" />
                            立即同步
                          </Button>
                          <Button
                            size="sm"
                            variant="destructive"
                            onClick={() => void handleDisconnect(acc)}
                          >
                            <Unplug className="h-3.5 w-3.5" />
                            断开连接
                          </Button>
                        </>
                      )}
                    </div>
                  </div>
                );
              })
            )}
          </CardContent>
        </Card>
      </div>
    </main>
  );
}
