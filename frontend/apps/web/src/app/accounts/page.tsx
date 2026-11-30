"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowLeft,
  CheckCircle2,
  KeyRound,
  Pencil,
  RefreshCw,
  ShieldAlert,
  Unplug,
} from "lucide-react";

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
import { Label } from "@/components/ui/label";
import {
  ACCOUNT_COLOR_LABELS,
  ACCOUNT_COLOR_TAGS,
  IMAP_PROVIDER_CONFIGS,
  formatOAuthCallbackFeedback,
  getAccountColorClasses,
  getProviderBadgeClasses,
  getProviderLabel,
} from "@/lib/account-display";
import {
  apiClient,
  ApiClientError,
  type AccountColorTag,
  type EmailAccountItem,
  type ImapAccountProvider,
  type SyncRunItem,
} from "@/lib/api-client";
import { formatMailDate, isTerminalSyncStatus, LatestRequestGate } from "@/lib/format";

type AccountSettingsPatch = Parameters<typeof apiClient.updateAccount>[1];

/** 编辑单个账号，提交字段差异以保留工作区其他会话的设置。 */
function AccountSettingsForm({
  account,
  saving,
  onSave,
  onCancel,
}: {
  account: EmailAccountItem;
  saving: boolean;
  onSave: (patch: AccountSettingsPatch) => void;
  onCancel: () => void;
}) {
  const formId = `account-settings-${account.id}`;
  const [displayName, setDisplayName] = useState(account.display_name ?? "");
  const [colorTag, setColorTag] = useState<AccountColorTag | "">(
    account.color_tag ?? ""
  );
  const [aiEnabled, setAiEnabled] = useState(account.ai_enabled);
  const [defaultSender, setDefaultSender] = useState(
    account.is_default_sender ?? false
  );

  /** 将清空的展示字段转换为 null，省略未编辑的布尔设置。 */
  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const alias = displayName.trim() || null;
    const color = colorTag || null;
    const patch: AccountSettingsPatch = {};
    if (alias !== (account.display_name ?? null)) patch.display_name = alias;
    if (color !== (account.color_tag ?? null)) patch.color_tag = color;
    if (aiEnabled !== account.ai_enabled) patch.ai_enabled = aiEnabled;
    if (defaultSender !== (account.is_default_sender ?? false)) {
      patch.is_default_sender = defaultSender;
    }
    onSave(patch);
  }

  return (
    <form
      id={formId}
      onSubmit={handleSubmit}
      className="border-t border-border/60 pt-3"
    >
      <fieldset disabled={saving} className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor={`${formId}-name`}>账号别名</Label>
            <Input
              id={`${formId}-name`}
              maxLength={120}
              placeholder={account.email_address}
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={`${formId}-color`}>账号色标</Label>
            <select
              id={`${formId}-color`}
              className="flex h-9 w-full rounded-xl border border-border/80 bg-white/65 px-3 py-1 text-sm shadow-sm backdrop-blur-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring dark:border-white/15 dark:bg-slate-900/55"
              value={colorTag}
              onChange={(event) =>
                setColorTag(event.target.value as AccountColorTag | "")
              }
            >
              <option value="">无色标</option>
              {ACCOUNT_COLOR_TAGS.map((tag) => (
                <option key={tag} value={tag}>
                  {ACCOUNT_COLOR_LABELS[tag]}
                </option>
              ))}
            </select>
          </div>
        </div>
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={defaultSender}
            onChange={(event) => setDefaultSender(event.target.checked)}
            className="h-4 w-4 rounded border-input"
          />
          <span>设为默认发件账号</span>
        </label>
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={aiEnabled}
            onChange={(event) => setAiEnabled(event.target.checked)}
            className="h-4 w-4 rounded border-input"
          />
          <span>启用 AI 自动分类与摘要</span>
        </label>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" size="sm">
            {saving ? "正在保存…" : "保存设置"}
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
            取消
          </Button>
        </div>
      </fieldset>
    </form>
  );
}

/** 管理当前工作区的邮箱绑定、同步及账号设置。 */
export default function AccountsPage() {
  const router = useRouter();
  const [accounts, setAccounts] = useState<EmailAccountItem[]>([]);
  const [bindingOpen, setBindingOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const accountRequests = useRef(new LatestRequestGate());
  const [editingAccount, setEditingAccount] = useState<EmailAccountItem | null>(
    null
  );
  const [savingSettings, setSavingSettings] = useState(false);

  const [selectedMode, setSelectedMode] = useState<
    ImapAccountProvider | "gmail_oauth"
  >("imap_qq");
  const [gmailOAuthEnabled, setGmailOAuthEnabled] = useState(false);
  const [startingOAuth, setStartingOAuth] = useState(false);
  const [emailAddress, setEmailAddress] = useState("");
  const [authCode, setAuthCode] = useState("");
  const [syncMonths, setSyncMonths] = useState(3);
  const [aiEnabled, setAiEnabled] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  const isOAuthMode = selectedMode === "gmail_oauth";
  const providerConfig = isOAuthMode
    ? null
    : IMAP_PROVIDER_CONFIGS[selectedMode];

  const [feedback, setFeedback] = useState<{
    type: "ok" | "err";
    text: string;
  } | null>(null);
  const [activeRun, setActiveRun] = useState<SyncRunItem | null>(null);

  /** 只接收最新列表请求，避免同步轮询的较旧响应覆盖刚保存的设置。 */
  const loadAccounts = useCallback(async () => {
    const gate = accountRequests.current;
    const request = gate.next();
    try {
      const list = await apiClient.listAccounts();
      if (gate.isLatest(request)) setAccounts(list);
    } catch {
      // 401 已由 apiClient 自动跳转
    } finally {
      if (gate.isLatest(request)) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!apiClient.session.getAccessToken()) {
      router.replace("/login");
      return;
    }
    const params = new URLSearchParams(window.location.search);
    const oauthFeedback = formatOAuthCallbackFeedback(
      params.get("oauth"),
      params.get("reason")
    );
    if (oauthFeedback) {
      setFeedback(oauthFeedback);
      window.history.replaceState({}, "", window.location.pathname);
    }
    void loadAccounts();
    void apiClient
      .getAccountCapabilities()
      .then((cap) => setGmailOAuthEnabled(Boolean(cap.gmail_oauth_enabled)))
      .catch(() => setGmailOAuthEnabled(false));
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

  /** 通过顶层表单导航建立本次授权的 API 会话，兼容前后端跨站部署。 */
  async function handleStartGmailOAuth(accountId?: string) {
    setFeedback(null);
    setStartingOAuth(true);
    try {
      const browserProof = Array.from(crypto.getRandomValues(new Uint8Array(32)), (byte) =>
        byte.toString(16).padStart(2, "0")
      ).join("");
      const result = await apiClient.getGmailOAuthAuthorizeUrl(
        browserProof,
        accountId ? { account_id: accountId } : { ai_enabled: aiEnabled, sync_months: syncMonths }
      );
      const form = document.createElement("form");
      form.method = "POST";
      form.action = result.authorize_url;
      form.hidden = true;
      for (const [name, value] of Object.entries({
        launch_ticket: result.launch_ticket,
        browser_proof: browserProof,
      })) {
        const input = document.createElement("input");
        input.type = "hidden";
        input.name = name;
        input.value = value;
        form.append(input);
      }
      document.body.append(form);
      form.submit();
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "发起 Google OAuth 授权失败",
      });
      setStartingOAuth(false);
    }
  }

  async function handleBind(e: FormEvent) {
    e.preventDefault();
    if (selectedMode === "gmail_oauth") {
      await handleStartGmailOAuth();
      return;
    }
    setFeedback(null);
    setSubmitting(true);
    try {
      const created = await apiClient.bindImapAccount({
        provider: selectedMode,
        email_address: emailAddress,
        auth_code: authCode,
        ai_enabled: aiEnabled,
        sync_months: syncMonths,
      });
      setAuthCode("");
      setBindingOpen(false);
      setEmailAddress("");
      setFeedback({
        type: "ok",
        text: `成功绑定 ${getProviderLabel(created.provider)}（${created.email_address}），正在后台启动首次同步…`,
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

  /** 保存成功后立即更新卡片及默认标记，再重新加载工作区列表。 */
  async function handleSaveSettings(accountId: string, patch: AccountSettingsPatch) {
    if (Object.keys(patch).length === 0) {
      setEditingAccount(null);
      return;
    }
    setFeedback(null);
    setSavingSettings(true);
    try {
      const saved = await apiClient.updateAccount(accountId, patch);
      setAccounts((current) =>
        current.map((account) => {
          if (account.id === saved.id) return saved;
          if (
            patch.is_default_sender &&
            saved.is_default_sender &&
            account.is_default_sender
          ) {
            return { ...account, is_default_sender: false };
          }
          return account;
        })
      );
      setEditingAccount(null);
      setFeedback({ type: "ok", text: "已保存账号设置" });
      void loadAccounts();
    } catch (err) {
      const invalidSettings = err instanceof ApiClientError && err.status === 422;
      setFeedback({
        type: "err",
        text: invalidSettings
          ? "账号设置格式无效，请检查别名和色标"
          : err instanceof Error
            ? err.message
            : "保存账号设置失败",
      });
    } finally {
      setSavingSettings(false);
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

  const pageHeader = (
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
              邮箱账号管理
            </h1>
            <p className="mt-1 text-xs text-muted-foreground">
              支持 QQ 邮箱与 Gmail 接入，凭据采用 Fernet 加密存储，全链路零明文回显
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <ThemeToggle showLabel />
          <UserMenu />
        </div>
      </div>

  );
  const bindingGuide = (
      <div className="flex items-start gap-3 rounded-lg bg-muted p-4 text-xs leading-relaxed">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-600 dark:text-amber-300" />
        <div className="space-y-1">
          <p className="font-semibold">
            {providerConfig
              ? providerConfig.guideTitle
              : "Gmail OAuth 2.0 接入前必读："}
          </p>
          <ol className="list-decimal space-y-0.5 pl-4">
            {providerConfig ? (
              providerConfig.guideSteps.map((step) => <li key={step}>{step}</li>)
            ) : (
              <>
                <li>
                  需先在后端环境变量配置 Google Cloud OAuth 客户端（
                  <code>GOOGLE_OAUTH_CLIENT_ID</code> /{" "}
                  <code>GOOGLE_OAUTH_CLIENT_SECRET</code>）及回调地址；若部署环境无法直连
                  Google，可配置 <code>OUTBOUND_HTTP_PROXY</code> 走 HTTP 代理。
                </li>
                <li>
                  授权采用 PKCE + Redis 一次性 <code>state</code> 防重放保护，访问与刷新令牌经
                  Fernet 加密保存并按 <code>historyId</code> 增量同步，全链路零明文回显。
                </li>
                <li>
                  若 Google OAuth 应用处于 Testing 状态导致 7 天后令牌失效，账号卡片将提示「需重新授权」，点击一键重新授权即可恢复。
                </li>
              </>
            )}
          </ol>
        </div>
      </div>

  );
  const syncFeedback = (
    <>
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

    </>
  );
  const bindingForm = (
        <section id="account-binding" hidden={!bindingOpen} className="rounded-xl border bg-background">
          <CardHeader>
            <CardTitle className="text-base">
              {providerConfig
                ? providerConfig.cardTitle
                : "连接 Gmail（Google OAuth 2.0）"}
            </CardTitle>
            <CardDescription>
              {providerConfig
                ? "验证连通性通过后才会保存加密凭据并初始化文件夹"
                : "通过 Google 官方授权页面完成安全连接，支持 HTTP 出站代理与自动令牌刷新"}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form onSubmit={handleBind} className="space-y-4">
              <div className="space-y-2">
                <Label>邮箱服务商</Label>
                <div
                  role="group"
                  aria-label="选择邮箱服务商"
                  className="grid grid-cols-3 gap-2"
                >
                  {(
                    [
                      {
                        key: "imap_qq" as const,
                        label: IMAP_PROVIDER_CONFIGS.imap_qq.label,
                        sub: IMAP_PROVIDER_CONFIGS.imap_qq.connectingHost,
                      },
                      {
                        key: "imap_gmail" as const,
                        label: "Gmail 密码",
                        sub: IMAP_PROVIDER_CONFIGS.imap_gmail.connectingHost,
                      },
                      {
                        key: "gmail_oauth" as const,
                        label: "Gmail OAuth",
                        sub: gmailOAuthEnabled ? "REST API" : "未配置凭据",
                      },
                    ]
                  ).map((item) => {
                    const active = selectedMode === item.key;
                    return (
                      <button
                        key={item.key}
                        type="button"
                        aria-pressed={active}
                        onClick={() => {
                          setSelectedMode(item.key);
                          setFeedback(null);
                        }}
                        className={`rounded-xl border px-2.5 py-2 text-left text-xs font-medium transition-all ${
                          active
                            ? "border-primary bg-primary/12 text-primary shadow-sm dark:bg-primary/20 dark:text-indigo-200"
                            : "border-border/70 bg-white/50 text-muted-foreground hover:bg-white/80 dark:border-white/10 dark:bg-slate-900/40 dark:hover:bg-slate-900/70"
                        }`}
                      >
                        <div className="truncate font-semibold">{item.label}</div>
                        <div className="mt-0.5 truncate text-[10px] opacity-80">
                          {item.sub}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              {bindingGuide}
              {providerConfig && (
                <>
                  <div className="space-y-2">
                    <Label htmlFor="imap-email">{providerConfig.emailLabel}</Label>
                    <Input
                      id="imap-email"
                      type="email"
                      placeholder={providerConfig.emailPlaceholder}
                      required
                      value={emailAddress}
                      onChange={(e) => setEmailAddress(e.target.value)}
                    />
                  </div>

                  <div className="space-y-2">
                    <Label htmlFor="imap-auth-code">
                      {providerConfig.secretLabel}
                    </Label>
                    <Input
                      id="imap-auth-code"
                      type="password"
                      placeholder={providerConfig.secretPlaceholder}
                      required
                      value={authCode}
                      onChange={(e) => setAuthCode(e.target.value)}
                    />
                  </div>
                </>
              )}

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

              {isOAuthMode ? (
                <div className="space-y-2">
                  <Button
                    type="submit"
                    className="w-full"
                    disabled={startingOAuth || !gmailOAuthEnabled}
                  >
                    <KeyRound className="h-4 w-4" />
                    {startingOAuth
                      ? "正在跳转 Google 授权页面…"
                      : "使用 Google 账号安全授权连接"}
                  </Button>
                  {!gmailOAuthEnabled && (
                    <p className="text-xs text-muted-foreground">
                      当前后端未配置 Google OAuth 客户端凭据，请先在 <code>.env</code> 中填写{" "}
                      <code>GOOGLE_OAUTH_CLIENT_ID</code> 与{" "}
                      <code>GOOGLE_OAUTH_CLIENT_SECRET</code>，或切换至「Gmail 密码」使用应用专用密码接入。
                    </p>
                  )}
                </div>
              ) : (
                <Button type="submit" className="w-full" disabled={submitting}>
                  <KeyRound className="h-4 w-4" />
                  {submitting
                    ? `正在连接 ${providerConfig?.connectingHost} 验证…`
                    : "验证并加密绑定"}
                </Button>
              )}
            </form>
          </CardContent>
        </section>
  );
  return (
    <main className="mx-auto max-w-4xl space-y-5 p-4 sm:p-6">
      {pageHeader}
      {syncFeedback}
        <Card>
          <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0">
            <CardTitle className="text-base">已绑定账号</CardTitle>
            <Button size="sm" aria-expanded={bindingOpen} aria-controls="account-binding" onClick={() => setBindingOpen(!bindingOpen)}>
              {bindingOpen ? "收起绑定表单" : "绑定邮箱"}
            </Button>
          </CardHeader>
          <CardContent className="space-y-3">
            {bindingForm}
            {loading ? (
              <p className="text-sm text-muted-foreground">正在加载账号列表…</p>
            ) : accounts.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                当前工作区尚未绑定邮箱。选择「绑定邮箱」连接 QQ 邮箱或 Gmail。
              </p>
            ) : (
              accounts.map((acc) => {
                const connected = acc.connection_status === "connected";
                const isEditing = editingAccount?.id === acc.id;
                return (
                  <div
                    key={acc.id}
                    className="space-y-3 border-t py-4 text-sm"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="break-all font-medium">
                          {acc.email_address}
                        </p>
                        {acc.display_name && (
                          <p className="break-all text-xs text-muted-foreground">
                            {acc.display_name}
                          </p>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge className={getProviderBadgeClasses(acc.provider)}>
                          {getProviderLabel(acc.provider)}
                        </Badge>
                        {acc.color_tag && (
                          <Badge className={getAccountColorClasses(acc.color_tag)}>
                            {ACCOUNT_COLOR_LABELS[acc.color_tag] ?? acc.color_tag}
                          </Badge>
                        )}
                        {acc.is_default_sender && (
                          <Badge variant="outline">默认发件</Badge>
                        )}
                        <Badge
                          variant={
                            connected
                              ? "success"
                              : acc.connection_status === "reauth_required"
                                ? "destructive"
                                : "secondary"
                          }
                        >
                          {connected ? (
                            <span className="flex items-center gap-1">
                              <CheckCircle2 className="h-3 w-3" /> 已连接
                            </span>
                          ) : acc.connection_status === "reauth_required" ? (
                            "需重新授权"
                          ) : (
                            "已断开"
                          )}
                        </Badge>
                      </div>
                    </div>
                    <div className="grid gap-1 text-xs text-muted-foreground sm:grid-cols-3 sm:gap-4">
                      <p>AI 分类与摘要：{acc.ai_enabled ? "已启用" : "已停用"}</p>
                      <p>上次同步：{formatMailDate(acc.last_synced_at)}</p>
                      <p>
                        回填起点：{formatMailDate(acc.initial_cutoff_at)}
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        aria-expanded={isEditing}
                        aria-controls={`account-settings-${acc.id}`}
                        disabled={savingSettings}
                        onClick={() => {
                          setFeedback(null);
                          setEditingAccount(isEditing ? null : acc);
                        }}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                        编辑设置
                      </Button>
                      {acc.provider === "gmail_oauth" &&
                        ["reauth_required", "disconnected"].includes(acc.connection_status) && (
                        <Button
                          type="button"
                          size="sm"
                          disabled={startingOAuth || !gmailOAuthEnabled}
                          onClick={() => void handleStartGmailOAuth(acc.id)}
                        >
                          <KeyRound className="h-3.5 w-3.5" />
                          重新授权 Google
                        </Button>
                      )}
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
                    {isEditing && (
                      <AccountSettingsForm
                        account={editingAccount}
                        saving={savingSettings}
                        onSave={(patch) => void handleSaveSettings(acc.id, patch)}
                        onCancel={() => setEditingAccount(null)}
                      />
                    )}
                  </div>
                );
              })
            )}
          </CardContent>
        </Card>
    </main>
  );
}
