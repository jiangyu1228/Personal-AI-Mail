"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertTriangle,
  ArrowLeft,
  CheckSquare,
  ChevronLeft,
  ChevronRight,
  ClipboardCheck,
  Download,
  Inbox,
  LogOut,
  Mail,
  MailOpen,
  Menu,
  Paperclip,
  PenSquare,
  PlusCircle,
  RefreshCw,
  Reply,
  Search,
  Settings2,
  ShieldAlert,
  Sparkles,
  Star,
  Tag,
  X,
} from "lucide-react";

import {
  buildReplySubject,
  ComposeMailModal,
  extractReplyAddress,
  type ComposeInitialValues,
} from "@/components/mail/compose-and-confirm";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  apiClient,
  type EmailAccountItem,
  type MailMessageDetail,
  type MailMessageListItem,
  type SyncRunItem,
  type UserProfile,
} from "@/lib/api-client";
import {
  formatBytes,
  formatMailDate,
  isTerminalSyncStatus,
  LatestRequestGate,
} from "@/lib/format";

type QuickFilter = "all" | "unread" | "starred";
type AIFilterKey = "all" | "blocked" | (typeof AI_CATEGORIES)[number];

const AI_CATEGORIES = [
  "工作",
  "通知",
  "账单",
  "订阅推广",
  "安全验证",
  "其他",
] as const;

export default function InboxHomePage() {
  const router = useRouter();
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [accounts, setAccounts] = useState<EmailAccountItem[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState<string>("");
  const [quickFilter, setQuickFilter] = useState<QuickFilter>("all");
  const [aiFilter, setAiFilter] = useState<AIFilterKey>("all");
  const [searchInput, setSearchInput] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [page, setPage] = useState(1);
  const pageSize = 20;

  const [messages, setMessages] = useState<MailMessageListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loadingList, setLoadingList] = useState(true);

  const [selectedMessageId, setSelectedMessageId] = useState<string | null>(
    null
  );
  const [detail, setDetail] = useState<MailMessageDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [reanalyzingMessageId, setReanalyzingMessageId] = useState<
    string | null
  >(null);
  const [downloadingAttId, setDownloadingAttId] = useState<string | null>(null);

  const [activeRun, setActiveRun] = useState<SyncRunItem | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [bannerSuccess, setBannerSuccess] = useState<string | null>(null);
  const [composeOpen, setComposeOpen] = useState(false);
  const [composeInitial, setComposeInitial] =
    useState<ComposeInitialValues | null>(null);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const listGateRef = useRef(new LatestRequestGate());
  const detailGateRef = useRef(new LatestRequestGate());
  const selectedMessageIdRef = useRef<string | null>(null);

  useEffect(() => {
    selectedMessageIdRef.current = selectedMessageId;
  }, [selectedMessageId]);

  const loadMessages = useCallback(async () => {
    const ticket = listGateRef.current.next();
    setLoadingList(true);
    setBannerError(null);
    try {
      const res = await apiClient.listMessages({
        accountId: selectedAccountId || undefined,
        isRead: quickFilter === "unread" ? false : undefined,
        isStarred: quickFilter === "starred" ? true : undefined,
        aiCategory:
          aiFilter !== "all" && aiFilter !== "blocked" ? aiFilter : undefined,
        aiStatus: aiFilter === "blocked" ? "blocked_by_rule" : undefined,
        q: appliedQuery || undefined,
        page,
        pageSize,
      });
      if (listGateRef.current.isLatest(ticket)) {
        setMessages(res.items);
        setTotal(res.total);
      }
    } catch (err) {
      if (listGateRef.current.isLatest(ticket)) {
        setBannerError(
          err instanceof Error ? err.message : "加载邮件列表失败"
        );
      }
    } finally {
      if (listGateRef.current.isLatest(ticket)) {
        setLoadingList(false);
      }
    }
  }, [selectedAccountId, quickFilter, aiFilter, appliedQuery, page]);

  useEffect(() => {
    if (!apiClient.session.getAccessToken()) {
      router.replace("/login");
      return;
    }
    void (async () => {
      try {
        const [me, accs] = await Promise.all([
          apiClient.getMe(),
          apiClient.listAccounts(),
        ]);
        setProfile(me);
        setAccounts(accs);
      } catch {
        // 401 自动重定向
      }
    })();
  }, [router]);

  useEffect(() => {
    if (!apiClient.session.getAccessToken()) return;
    void loadMessages();
  }, [loadMessages]);

  const activeRunId = activeRun?.id ?? null;
  const activeRunIsRunning =
    activeRun?.status === "pending" || activeRun?.status === "running";

  useEffect(() => {
    if (!activeRunId || !activeRunIsRunning) {
      return;
    }
    let postAiRefreshTimer: number | null = null;
    const timer = window.setInterval(async () => {
      try {
        const updated = await apiClient.getSyncRun(activeRunId);
        setActiveRun(updated);
        if (isTerminalSyncStatus(updated.status)) {
          window.clearInterval(timer);
          void loadMessages();
          const accs = await apiClient.listAccounts();
          setAccounts(accs);
          // 后端在同步完成后异步执行 AI 分析，若有新入库邮件则延迟补刷一次列表
          if (
            updated.status === "completed" &&
            (updated.progress?.saved ?? 0) > 0
          ) {
            postAiRefreshTimer = window.setTimeout(() => {
              void loadMessages();
            }, 2500);
          }
        }
      } catch {
        window.clearInterval(timer);
      }
    }, 1500);
    return () => {
      window.clearInterval(timer);
      if (postAiRefreshTimer !== null) {
        window.clearTimeout(postAiRefreshTimer);
      }
    };
  }, [activeRunId, activeRunIsRunning, loadMessages]);

  async function handleSelectMessage(item: MailMessageListItem) {
    const ticket = detailGateRef.current.next();
    setSelectedMessageId(item.id);
    setLoadingDetail(true);
    try {
      let full = await apiClient.getMessageDetail(item.id);
      if (!full.is_read) {
        full = await apiClient.updateMessageFlags(item.id, { is_read: true });
        setMessages((prev) =>
          prev.map((m) => (m.id === item.id ? { ...m, is_read: true } : m))
        );
      }
      if (detailGateRef.current.isLatest(ticket)) {
        setDetail(full);
      }
    } catch (err) {
      if (detailGateRef.current.isLatest(ticket)) {
        setBannerError(
          err instanceof Error ? err.message : "加载邮件详情失败"
        );
      }
    } finally {
      if (detailGateRef.current.isLatest(ticket)) {
        setLoadingDetail(false);
      }
    }
  }

  async function handleToggleFlag(
    field: "is_read" | "is_starred",
    nextVal: boolean
  ) {
    if (!detail) return;
    try {
      const updated = await apiClient.updateMessageFlags(detail.id, {
        [field]: nextVal,
      });
      setDetail(updated);
      setMessages((prev) =>
        prev.map((m) =>
          m.id === detail.id ? { ...m, [field]: nextVal } : m
        )
      );
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "更新状态失败");
    }
  }

  async function handleDownload(attId: string, filename: string) {
    if (!detail) return;
    setDownloadingAttId(attId);
    setBannerError(null);
    try {
      await apiClient.downloadAttachment(detail.id, attId, filename);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "下载附件失败");
    } finally {
      setDownloadingAttId(null);
    }
  }

  async function handleReanalyze() {
    if (!detail) return;
    const targetId = detail.id;
    setReanalyzingMessageId(targetId);
    setBannerError(null);
    try {
      const res = await apiClient.reanalyzeMessage(targetId);
      setDetail((prev) =>
        prev && prev.id === targetId
          ? {
              ...prev,
              ai_category: res.category,
              ai_summary: res.summary,
              ai_status: res.status,
              ai_action_items: res.action_items,
              ai_model_name: res.model_name,
            }
          : prev
      );
      setMessages((prev) =>
        prev.map((m) =>
          m.id === targetId
            ? {
                ...m,
                ai_category: res.category,
                ai_summary: res.summary,
                ai_status: res.status,
              }
            : m
        )
      );
      // 若当前处于特定 AI 分类/安全拦截筛选视图，重分析后可能不再匹配该筛选，需刷新列表
      if (aiFilter !== "all") {
        void loadMessages();
      }
    } catch (err) {
      if (selectedMessageIdRef.current === targetId) {
        setBannerError(err instanceof Error ? err.message : "重新分析失败");
      }
    } finally {
      setReanalyzingMessageId((curr) => (curr === targetId ? null : curr));
    }
  }

  async function handleSyncClick() {
    setBannerError(null);
    const connectedAccounts = accounts.filter(
      (a) => a.connection_status === "connected"
    );
    const target = selectedAccountId
      ? connectedAccounts.find((a) => a.id === selectedAccountId)
      : connectedAccounts[0];

    if (!target) {
      router.push("/accounts");
      return;
    }

    try {
      const run = await apiClient.triggerSync(target.id, "auto");
      setActiveRun(run);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "触发同步失败");
    }
  }

  function handleSearchSubmit(e: FormEvent) {
    e.preventDefault();
    setPage(1);
    setAppliedQuery(searchInput);
  }

  function handleLogout() {
    apiClient.logout();
    router.replace("/login");
  }

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const isSyncing =
    activeRun?.status === "pending" || activeRun?.status === "running";

  const sidebarContent = (
    <div className="flex h-full flex-col justify-between p-4">
      <div className="space-y-6">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-primary-foreground">
              <Mail className="h-4 w-4" />
            </div>
            <div>
              <p className="text-sm font-semibold leading-none">AI Mail OS</p>
              <p className="mt-1 text-xs text-muted-foreground">
                {profile?.workspaces?.[0]?.name || "个人工作区"}
              </p>
            </div>
          </div>
          <button
            type="button"
            className="rounded-md p-1 md:hidden"
            onClick={() => setMobileMenuOpen(false)}
            aria-label="关闭菜单"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <Button
            className="w-full"
            onClick={() => {
              setMobileMenuOpen(false);
              setComposeInitial({
                accountId: selectedAccountId || undefined,
              });
              setComposeOpen(true);
            }}
          >
            <PenSquare className="h-4 w-4" />
            写邮件
          </Button>
          <Button
            variant="secondary"
            className="w-full"
            onClick={() => {
              setMobileMenuOpen(false);
              void handleSyncClick();
            }}
            disabled={isSyncing}
          >
            <RefreshCw
              className={`h-4 w-4 ${isSyncing ? "animate-spin" : ""}`}
            />
            {isSyncing ? "同步中…" : "手动同步"}
          </Button>
        </div>

        <nav className="space-y-1">
          <p className="px-2 pb-1 text-xs font-medium text-muted-foreground">
            视图筛选
          </p>
          {(
            [
              { key: "all", label: "全部邮件", icon: Inbox },
              { key: "unread", label: "未读邮件", icon: Mail },
              { key: "starred", label: "星标邮件", icon: Star },
            ] as const
          ).map((item) => {
            const Icon = item.icon;
            const active = quickFilter === item.key;
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => {
                  setQuickFilter(item.key);
                  setPage(1);
                  setMobileMenuOpen(false);
                }}
                className={`flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-sm transition-colors ${
                  active
                    ? "bg-primary/10 font-medium text-primary"
                    : "text-foreground hover:bg-accent"
                }`}
              >
                <Icon className="h-4 w-4" />
                {item.label}
              </button>
            );
          })}
        </nav>

        <div className="space-y-1.5">
          <div className="flex items-center justify-between px-2">
            <span className="text-xs font-medium text-muted-foreground">
              AI 智能分类
            </span>
            <Link
              href="/settings/ai-rules"
              className="text-xs text-primary hover:underline"
              onClick={() => setMobileMenuOpen(false)}
            >
              规则
            </Link>
          </div>
          <div className="flex flex-wrap gap-1 px-1">
            <button
              type="button"
              onClick={() => {
                setAiFilter("all");
                setPage(1);
                setMobileMenuOpen(false);
              }}
              className={`rounded-md px-2 py-1 text-xs transition-colors ${
                aiFilter === "all"
                  ? "bg-primary/10 font-medium text-primary"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground"
              }`}
            >
              全部
            </button>
            {AI_CATEGORIES.map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => {
                  setAiFilter(cat);
                  setPage(1);
                  setMobileMenuOpen(false);
                }}
                className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs transition-colors ${
                  aiFilter === cat
                    ? "bg-primary/10 font-medium text-primary"
                    : "text-muted-foreground hover:bg-accent hover:text-foreground"
                }`}
              >
                <Tag className="h-3 w-3" />
                {cat}
              </button>
            ))}
            <button
              type="button"
              onClick={() => {
                setAiFilter("blocked");
                setPage(1);
                setMobileMenuOpen(false);
              }}
              className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs transition-colors ${
                aiFilter === "blocked"
                  ? "bg-amber-100 font-medium text-amber-800"
                  : "text-amber-700/80 hover:bg-amber-50"
              }`}
            >
              <ShieldAlert className="h-3 w-3" />
              安全拦截
            </button>
          </div>
        </div>

        <div className="space-y-1.5">
          <div className="flex items-center justify-between px-2">
            <span className="text-xs font-medium text-muted-foreground">
              邮箱账号
            </span>
            <Link
              href="/accounts"
              className="text-xs text-primary hover:underline"
              onClick={() => setMobileMenuOpen(false)}
            >
              管理
            </Link>
          </div>

          <button
            type="button"
            onClick={() => {
              setSelectedAccountId("");
              setPage(1);
              setMobileMenuOpen(false);
            }}
            className={`flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-xs transition-colors ${
              selectedAccountId === ""
                ? "bg-accent font-medium"
                : "hover:bg-accent/60"
            }`}
          >
            <span>全部已绑定邮箱</span>
          </button>

          {accounts.map((acc) => (
            <button
              key={acc.id}
              type="button"
              onClick={() => {
                setSelectedAccountId(acc.id);
                setPage(1);
                setMobileMenuOpen(false);
              }}
              className={`flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-xs transition-colors ${
                selectedAccountId === acc.id
                  ? "bg-accent font-medium"
                  : "hover:bg-accent/60"
              }`}
            >
              <span className="truncate">{acc.email_address}</span>
              <span
                className={`h-2 w-2 shrink-0 rounded-full ${
                  acc.connection_status === "connected"
                    ? "bg-emerald-500"
                    : "bg-slate-300"
                }`}
              />
            </button>
          ))}

          {accounts.length === 0 && (
            <Link href="/accounts" className="block pt-1">
              <Button variant="outline" size="sm" className="w-full text-xs">
                <PlusCircle className="h-3.5 w-3.5" />
                绑定 QQ 邮箱
              </Button>
            </Link>
          )}
        </div>
      </div>

      <div className="space-y-2 border-t pt-3">
        <Link href="/approvals" className="block">
          <Button variant="ghost" size="sm" className="w-full justify-start">
            <ClipboardCheck className="h-4 w-4" />
            发信审批记录
          </Button>
        </Link>
        <Link href="/settings/ai-rules" className="block">
          <Button variant="ghost" size="sm" className="w-full justify-start">
            <ShieldAlert className="h-4 w-4" />
            AI 拦截规则设置
          </Button>
        </Link>
        <Link href="/accounts" className="block">
          <Button variant="ghost" size="sm" className="w-full justify-start">
            <Settings2 className="h-4 w-4" />
            邮箱账号与授权码
          </Button>
        </Link>
        <Button
          variant="ghost"
          size="sm"
          className="w-full justify-start text-muted-foreground"
          onClick={handleLogout}
        >
          <LogOut className="h-4 w-4" />
          退出登录 ({profile?.email || ""})
        </Button>
      </div>
    </div>
  );

  return (
    <div className="flex h-screen overflow-hidden bg-background">
      {/* 桌面端固定侧边栏 */}
      <aside className="hidden w-64 shrink-0 border-r bg-card md:block">
        {sidebarContent}
      </aside>

      {/* 移动端抽屉侧边栏 */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-50 flex md:hidden">
          <div className="w-72 bg-card shadow-xl">{sidebarContent}</div>
          <div
            className="flex-1 bg-black/30"
            onClick={() => setMobileMenuOpen(false)}
          />
        </div>
      )}

      {/* 右侧主区域 */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* 顶部搜索与状态栏 */}
        <header className="flex items-center gap-2 border-b bg-card px-3 py-2.5 sm:px-4">
          <Button
            variant="ghost"
            size="icon"
            className="md:hidden"
            onClick={() => setMobileMenuOpen(true)}
            aria-label="打开导航菜单"
          >
            <Menu className="h-5 w-5" />
          </Button>

          <form
            onSubmit={handleSearchSubmit}
            className="flex flex-1 items-center gap-2"
          >
            <div className="relative flex-1 max-w-xl">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="搜索主题、发件人或邮件纯文本内容…"
                className="pl-9"
              />
            </div>
            <Button type="submit" variant="secondary" size="sm">
              搜索
            </Button>
            {appliedQuery && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  setSearchInput("");
                  setAppliedQuery("");
                  setPage(1);
                }}
              >
                清除
              </Button>
            )}
          </form>
        </header>

        {/* 同步进度提示或错误横幅 */}
        {activeRun && (
          <div className="flex items-center justify-between border-b bg-primary/5 px-4 py-1.5 text-xs">
            <span>
              {activeRun.status === "completed"
                ? `同步完成：共检查 ${activeRun.progress?.total ?? 0} 封，新入库 ${activeRun.progress?.saved ?? 0} 封`
                : activeRun.status === "failed"
                  ? `同步中断 (${activeRun.error_code || "网络错误"})，下次同步将自动从断点续传`
                  : `正在同步：已处理 ${activeRun.progress?.processed ?? 0} / ${activeRun.progress?.total ?? 0} 封`}
            </span>
            <button
              type="button"
              className="text-muted-foreground hover:text-foreground"
              onClick={() => setActiveRun(null)}
            >
              关闭
            </button>
          </div>
        )}

        {bannerSuccess && (
          <div className="flex items-center justify-between border-b border-emerald-200 bg-emerald-50 px-4 py-2 text-xs text-emerald-800">
            <span>{bannerSuccess}</span>
            <button type="button" onClick={() => setBannerSuccess(null)}>
              关闭
            </button>
          </div>
        )}

        {bannerError && (
          <div
            role="alert"
            className="flex items-center justify-between border-b border-red-200 bg-red-50 px-4 py-2 text-xs text-red-700"
          >
            <span>{bannerError}</span>
            <button type="button" onClick={() => setBannerError(null)}>
              关闭
            </button>
          </div>
        )}

        {/* 列表 + 纯文本详情双栏 */}
        <div className="flex min-h-0 flex-1">
          {/* 邮件列表栏 */}
          <section
            className={`flex w-full flex-col border-r bg-card md:w-96 lg:w-[420px] shrink-0 ${
              selectedMessageId ? "hidden md:flex" : "flex"
            }`}
          >
            <div className="flex items-center justify-between border-b px-4 py-2 text-xs text-muted-foreground">
              <span>共 {total} 封邮件</span>
              <div className="flex items-center gap-1">
                <Button
                  variant="ghost"
                  size="icon"
                  className="h-7 w-7"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  aria-label="上一页"
                >
                  <ChevronLeft className="h-4 w-4" />
                </Button>
                <span>
                  {page} / {totalPages}
                </span>
                <Button
                  variant="ghost"
                  size="icon"
                  className="h-7 w-7"
                  disabled={page >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  aria-label="下一页"
                >
                  <ChevronRight className="h-4 w-4" />
                </Button>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto divide-y">
              {loadingList ? (
                <div className="p-6 text-center text-sm text-muted-foreground">
                  正在加载收件箱…
                </div>
              ) : messages.length === 0 ? (
                <div className="space-y-3 p-8 text-center text-sm text-muted-foreground">
                  <p>暂无符合条件的邮件</p>
                  {accounts.length === 0 ? (
                    <Link href="/accounts">
                      <Button size="sm" variant="outline">
                        前往绑定 QQ 邮箱
                      </Button>
                    </Link>
                  ) : (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => void handleSyncClick()}
                    >
                      立即拉取近 3 个月邮件
                    </Button>
                  )}
                </div>
              ) : (
                messages.map((msg) => {
                  const selected = msg.id === selectedMessageId;
                  return (
                    <button
                      key={msg.id}
                      type="button"
                      onClick={() => void handleSelectMessage(msg)}
                      className={`w-full space-y-1.5 px-4 py-3 text-left transition-colors hover:bg-accent/50 ${
                        selected ? "bg-accent" : ""
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-2">
                          {!msg.is_read && (
                            <span
                              className="h-2 w-2 shrink-0 rounded-full bg-primary"
                              title="未读"
                            />
                          )}
                          <span
                            className={`truncate text-sm ${
                              msg.is_read
                                ? "text-foreground"
                                : "font-semibold text-foreground"
                            }`}
                          >
                            {msg.sender}
                          </span>
                        </div>
                        <span className="shrink-0 text-[11px] text-muted-foreground">
                          {formatMailDate(msg.received_at)}
                        </span>
                      </div>

                      <div className="flex items-center justify-between gap-2">
                        <p
                          className={`truncate text-sm ${
                            msg.is_read ? "text-foreground/90" : "font-medium"
                          }`}
                        >
                          {msg.subject || "(无主题)"}
                        </p>
                        <div className="flex shrink-0 items-center gap-1.5">
                          {msg.attachment_count > 0 && (
                            <span className="inline-flex items-center gap-0.5 text-xs text-muted-foreground">
                              <Paperclip className="h-3.5 w-3.5" />
                              {msg.attachment_count}
                            </span>
                          )}
                          {msg.is_starred && (
                            <Star className="h-3.5 w-3.5 fill-amber-400 text-amber-400" />
                          )}
                        </div>
                      </div>

                      {(msg.ai_category ||
                        msg.ai_status === "blocked_by_rule" ||
                        msg.ai_status === "failed") && (
                        <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                          {msg.ai_category && (
                            <Badge variant="default">{msg.ai_category}</Badge>
                          )}
                          {msg.ai_status === "blocked_by_rule" && (
                            <Badge variant="warning">
                              <ShieldAlert className="mr-1 h-3 w-3" />
                              已由安全规则拦截
                            </Badge>
                          )}
                          {msg.ai_status === "failed" && (
                            <Badge variant="outline">AI 分析未完成</Badge>
                          )}
                        </div>
                      )}

                      <p className="line-clamp-2 text-xs text-muted-foreground">
                        {msg.ai_summary || msg.snippet || "(空正文)"}
                      </p>
                    </button>
                  );
                })
              )}
            </div>
          </section>

          {/* 邮件纯文本详情栏 */}
          <section
            className={`min-w-0 flex-1 flex-col bg-background ${
              selectedMessageId ? "flex" : "hidden md:flex"
            }`}
          >
            {!selectedMessageId ? (
              <div className="flex flex-1 items-center justify-center p-8 text-sm text-muted-foreground">
                在左侧选择一封邮件查看纯文本详情与附件
              </div>
            ) : loadingDetail || !detail ? (
              <div className="flex flex-1 items-center justify-center p-8 text-sm text-muted-foreground">
                正在读取邮件内容…
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col">
                {/* 详情操作顶栏 */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-card px-4 py-2.5">
                  <Button
                    variant="ghost"
                    size="sm"
                    className="md:hidden"
                    onClick={() => setSelectedMessageId(null)}
                  >
                    <ArrowLeft className="h-4 w-4" />
                    返回列表
                  </Button>

                  <div className="flex items-center gap-2 ml-auto">
                    <Button
                      size="sm"
                      onClick={() => {
                        setComposeInitial({
                          accountId: detail.account_id,
                          replyToMessageId: detail.id,
                          to: extractReplyAddress(detail.sender),
                          subject: buildReplySubject(detail.subject),
                        });
                        setComposeOpen(true);
                      }}
                    >
                      <Reply className="h-3.5 w-3.5" />
                      回复邮件
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        void handleToggleFlag("is_read", !detail.is_read)
                      }
                    >
                      {detail.is_read ? (
                        <>
                          <Mail className="h-3.5 w-3.5" /> 标为未读
                        </>
                      ) : (
                        <>
                          <MailOpen className="h-3.5 w-3.5" /> 标为已读
                        </>
                      )}
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        void handleToggleFlag("is_starred", !detail.is_starred)
                      }
                    >
                      <Star
                        className={`h-3.5 w-3.5 ${
                          detail.is_starred
                            ? "fill-amber-400 text-amber-400"
                            : ""
                        }`}
                      />
                      {detail.is_starred ? "取消星标" : "星标"}
                    </Button>
                  </div>
                </div>

                {/* 邮件头、附件区与纯文本正文 */}
                <div className="flex-1 overflow-y-auto p-4 sm:p-6 space-y-5">
                  <div className="space-y-2 border-b pb-4">
                    <h2 className="text-lg font-semibold leading-snug break-words">
                      {detail.subject || "(无主题)"}
                    </h2>
                    <div className="space-y-1 text-xs text-muted-foreground">
                      <p>
                        <strong className="text-foreground">发件人：</strong>
                        {detail.sender}
                      </p>
                      {detail.to_recipients.length > 0 && (
                        <p className="break-all">
                          <strong className="text-foreground">收件人：</strong>
                          {detail.to_recipients.join(", ")}
                        </p>
                      )}
                      {detail.cc_recipients.length > 0 && (
                        <p className="break-all">
                          <strong className="text-foreground">抄送：</strong>
                          {detail.cc_recipients.join(", ")}
                        </p>
                      )}
                      <p>
                        <strong className="text-foreground">时间：</strong>
                        {formatMailDate(detail.received_at)}
                        {detail.folder_name && ` · 文件夹：${detail.folder_name}`}
                      </p>
                    </div>
                  </div>

                  {/* AI 整理摘要、拦截状态与待办清单卡片 */}
                  <div className="rounded-xl border bg-card p-4 space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-foreground">
                          <Sparkles className="h-3.5 w-3.5 text-primary" />
                          AI 智能整理
                        </span>
                        {detail.ai_category && (
                          <Badge variant="default">{detail.ai_category}</Badge>
                        )}
                        {detail.ai_status === "blocked_by_rule" && (
                          <Badge variant="warning">
                            <ShieldAlert className="mr-1 h-3 w-3" />
                            已由安全规则拦截（未发送至云端）
                          </Badge>
                        )}
                        {detail.ai_status === "failed" && (
                          <Badge variant="outline">
                            <AlertTriangle className="mr-1 h-3 w-3 text-amber-600" />
                            分析失败
                          </Badge>
                        )}
                        {detail.ai_model_name && (
                          <span className="text-[11px] text-muted-foreground">
                            {detail.ai_model_name}
                          </span>
                        )}
                      </div>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={reanalyzingMessageId === detail.id}
                        onClick={() => void handleReanalyze()}
                      >
                        <RefreshCw
                          className={`h-3.5 w-3.5 ${
                            reanalyzingMessageId === detail.id
                              ? "animate-spin"
                              : ""
                          }`}
                        />
                        {reanalyzingMessageId === detail.id
                          ? "分析中…"
                          : "重新分析"}
                      </Button>
                    </div>

                    {detail.ai_summary ? (
                      <p className="text-sm text-foreground/90 leading-relaxed">
                        {detail.ai_summary}
                      </p>
                    ) : (
                      <p className="text-xs text-muted-foreground">
                        该邮件尚未生成 AI 摘要，可点击右侧「重新分析」立即触发。
                      </p>
                    )}

                    {detail.ai_action_items &&
                      detail.ai_action_items.length > 0 && (
                        <div className="space-y-1.5 border-t pt-2.5">
                          <p className="text-xs font-medium text-muted-foreground">
                            提取待办（{detail.ai_action_items.length} 项）
                          </p>
                          <ul className="space-y-1.5">
                            {detail.ai_action_items.map((item, idx) => (
                              <li
                                key={`${item.title}-${idx}`}
                                className="flex items-start justify-between gap-2 text-xs"
                              >
                                <span className="inline-flex items-start gap-1.5 text-foreground">
                                  <CheckSquare className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" />
                                  <span>{item.title}</span>
                                </span>
                                {item.due_hint && (
                                  <Badge
                                    variant="secondary"
                                    className="shrink-0"
                                  >
                                    {item.due_hint}
                                  </Badge>
                                )}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                  </div>

                  {detail.attachments.length > 0 && (
                    <div className="space-y-2">
                      <p className="text-xs font-medium text-muted-foreground">
                        附件（{detail.attachments.length} 个）
                      </p>
                      <div className="grid gap-2 sm:grid-cols-2">
                        {detail.attachments.map((att) => (
                          <div
                            key={att.id}
                            className="flex items-center justify-between gap-3 rounded-lg border bg-card px-3 py-2 text-xs"
                          >
                            <div className="min-w-0 space-y-0.5">
                              <p className="truncate font-medium">
                                {att.filename}
                              </p>
                              <p className="text-muted-foreground">
                                {formatBytes(att.size_bytes)} · SHA256{" "}
                                {att.checksum_sha256.slice(0, 8)}
                              </p>
                            </div>
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={downloadingAttId === att.id}
                              onClick={() =>
                                void handleDownload(att.id, att.filename)
                              }
                            >
                              <Download className="h-3.5 w-3.5" />
                              {downloadingAttId === att.id ? "下载中" : "下载"}
                            </Button>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  <article className="rounded-xl border bg-card p-4 sm:p-5">
                    <pre className="whitespace-pre-wrap break-words font-sans text-sm leading-relaxed text-foreground">
                      {detail.body_text || "(该邮件不含可展示的纯文本内容)"}
                    </pre>
                  </article>
                </div>
              </div>
            )}
          </section>
        </div>
      </div>

      <ComposeMailModal
        open={composeOpen}
        accounts={accounts}
        initialValues={composeInitial}
        onClose={() => setComposeOpen(false)}
        onSentSuccess={(executed) => {
          setComposeOpen(false);
          const rcpts = (executed.payload.to_recipients || []).join(", ");
          setBannerSuccess(
            `邮件已通过人工确认并由 QQ SMTP 成功发出（收件人：${rcpts}）`
          );
        }}
      />
    </div>
  );
}
