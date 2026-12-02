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
  Mail,
  MailOpen,
  Paperclip,
  PenSquare,
  PlusCircle,
  RefreshCw,
  Reply,
  RotateCcw,
  Settings2,
  ShieldAlert,
  Sparkles,
  Star,
  Tag,
  Trash2,
  X,
} from "lucide-react";

import {
  AdvancedSearchPanel,
  DEFAULT_ADVANCED_FILTERS,
  HighlightedText,
  type AdvancedFilterState,
} from "@/components/mail/advanced-search-panel";
import {
  buildReplySubject,
  ComposeMailModal,
  extractReplyAddress,
  type ComposeInitialValues,
} from "@/components/mail/compose-and-confirm";
import {
  DeleteApprovalConfirmModal,
  type DeleteTargetPreview,
} from "@/components/mail/delete-approval-modal";
import { ThemeToggle } from "@/components/theme-toggle";
import { UserMenu } from "@/components/user-menu";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { MailAssistant } from "@/components/mail/mail-assistant";
import { draftDisposition, explicitRecipient, type AssistantAction } from "@/lib/assistant-actions";
import { assistantDateBounds } from "@/lib/assistant-search";
import {
  getAccountColorClasses,
  getProviderShortLabel,
} from "@/lib/account-display";
import {
  apiClient,
  type BatchMailAction,
  type EmailAccountItem,
  type MailMessageDetail,
  type MailMessageListItem,
  type MailStats,
  type SyncRunItem,
  type UserProfile,
} from "@/lib/api-client";
import {
  buildMailViewSignature,
  formatBytes,
  formatMailDate,
  isTerminalSyncStatus,
  isViewUnchanged,
  LatestRequestGate,
  pruneSelectedIds,
  resolveMailSortBy,
  splitSearchTerms,
} from "@/lib/format";

const MAIL_REFRESH_DEBOUNCE_MS = 500;
const VISIBILITY_REFRESH_INTERVAL_MS = 30_000;

type QuickFilter = "all" | "unread" | "starred" | "trash";
type AIFilterKey = "all" | "blocked" | (typeof AI_CATEGORIES)[number];

const AI_CATEGORIES = [
  "工作",
  "通知",
  "账单",
  "订阅推广",
  "安全验证",
  "其他",
] as const;

const AVATAR_GRADIENTS = [
  "from-blue-500 to-indigo-600",
  "from-violet-500 to-purple-600",
  "from-emerald-500 to-teal-600",
  "from-amber-500 to-orange-600",
  "from-sky-500 to-blue-600",
  "from-rose-500 to-pink-600",
] as const;

function getSenderInitialAndGradient(sender: string): {
  initial: string;
  gradient: string;
} {
  const cleaned = (sender || "")
    .replace(/<[^>]*>/g, "")
    .replace(/["'()（）【】\[\]]/g, "")
    .trim();
  const source = cleaned || sender || "M";
  const initial = Array.from(source)[0]?.toUpperCase() || "M";
  let hash = 0;
  for (let i = 0; i < source.length; i += 1) {
    hash = (hash * 31 + source.charCodeAt(i)) >>> 0;
  }
  return {
    initial,
    gradient: AVATAR_GRADIENTS[hash % AVATAR_GRADIENTS.length],
  };
}

export default function InboxHomePage() {
  const router = useRouter();
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [accounts, setAccounts] = useState<EmailAccountItem[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState<string>("");
  const [quickFilter, setQuickFilter] = useState<QuickFilter>("all");
  const [aiFilter, setAiFilter] = useState<AIFilterKey>("all");
  const [searchInput, setSearchInput] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [advancedFilters, setAdvancedFilters] = useState<AdvancedFilterState>(
    DEFAULT_ADVANCED_FILTERS
  );
  const [page, setPage] = useState(1);
  const pageSize = 20;

  const [messages, setMessages] = useState<MailMessageListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loadingList, setLoadingList] = useState(true);
  const [mailStats, setMailStats] = useState<MailStats | null>(null);

  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [batchBusy, setBatchBusy] = useState(false);
  const [deleteTargets, setDeleteTargets] = useState<
    DeleteTargetPreview[] | null
  >(null);

  const [selectedMessageId, setSelectedMessageId] = useState<string | null>(
    null
  );
  const [detail, setDetail] = useState<MailMessageDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [reanalyzingMessageId, setReanalyzingMessageId] = useState<
    string | null
  >(null);
  const [downloadingAttId, setDownloadingAttId] = useState<string | null>(null);
  const [checkedTodoKeys, setCheckedTodoKeys] = useState<Record<string, boolean>>(
    {}
  );

  const [activeRuns, setActiveRuns] = useState<SyncRunItem[]>([]);
  const [syncBannerOpen, setSyncBannerOpen] = useState(false);
  const [syncAllSubmitting, setSyncAllSubmitting] = useState(false);
  const [syncAccountsSubmitting, setSyncAccountsSubmitting] = useState<string[]>([]);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [bannerSuccess, setBannerSuccess] = useState<string | null>(null);
  const [newMailCount, setNewMailCount] = useState(0);
  const [aiRefreshTarget, setAiRefreshTarget] = useState<{ id: string } | null>(null);
  const [composeOpen, setComposeOpen] = useState(false);
  const [composeInitial, setComposeInitial] =
    useState<ComposeInitialValues | null>(null);
  const [savedDraft, setSavedDraft] = useState<ComposeInitialValues | null>(null);
  const [sessionEnded, setSessionEnded] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [listRefreshNonce, setListRefreshNonce] = useState(0);
  const listGateRef = useRef(new LatestRequestGate());
  const detailGateRef = useRef(new LatestRequestGate());
  const statsGateRef = useRef(new LatestRequestGate());
  const loadedViewRef = useRef<string | null>(null);
  const lastListRefreshAtRef = useRef(0);

  const currentSortBy = resolveMailSortBy(appliedQuery, advancedFilters.searchMode, advancedFilters.sortBy);
  const currentViewSignature = buildMailViewSignature({
    accountId: selectedAccountId,
    quickFilter,
    aiFilter,
    appliedQuery,
    sender: advancedFilters.sender,
    hasAttachment: advancedFilters.hasAttachment,
    dateFrom: advancedFilters.dateFrom,
    dateTo: advancedFilters.dateTo,
    searchScope: advancedFilters.searchScope,
    searchMode: advancedFilters.searchMode,
    sortBy: currentSortBy,
    page,
  });
  const viewSignatureRef = useRef(currentViewSignature);
  const aiFilterRef = useRef<AIFilterKey>(aiFilter);
  const selectedMessageIdRef = useRef<string | null>(selectedMessageId);

  const requestLatestListRefresh = useCallback(() => {
    listGateRef.current.next();
    setListRefreshNonce((n) => n + 1);
  }, []);

  useEffect(() => {
    // 在提交后的 effect 阶段同步最新视图与选中状态，保持 render 阶段纯净且先于后续列表刷新 effect 执行
    viewSignatureRef.current = currentViewSignature;
    aiFilterRef.current = aiFilter;
    selectedMessageIdRef.current = selectedMessageId;
  }, [currentViewSignature, aiFilter, selectedMessageId]);

  useEffect(() => {
    // 切换视图、筛选或页码时同步清空勾选，防止异步加载窗口期内批量按钮误操作上一视图邮件
    setSelectedIds([]);
  }, [currentViewSignature]);

  const loadStats = useCallback(async (signal?: AbortSignal) => {
    const ticket = statsGateRef.current.next();
    try {
      const stats = await apiClient.getMailStats(signal);
      if (!signal?.aborted && statsGateRef.current.isLatest(ticket)) {
        setMailStats(stats);
      }
    } catch {
      // 统计刷新失败不阻断主列表
    }
  }, []);

  const loadMessages = useCallback(async (silent = false, signal?: AbortSignal) => {
    const expectedSignature = currentViewSignature;
    const ticket = listGateRef.current.next();
    const quietly = silent && loadedViewRef.current === expectedSignature;
    if (!quietly) {
      setLoadingList(true);
      setBannerError(null);
    }
    const isTrashView = quickFilter === "trash";
    const bounds = assistantDateBounds(advancedFilters.dateFrom, advancedFilters.dateTo);

    try {
      const res = await apiClient.listMessages({
        accountId: selectedAccountId || undefined,
        onlyDeleted: isTrashView,
        isRead: !isTrashView && quickFilter === "unread" ? false : undefined,
        isStarred: !isTrashView && quickFilter === "starred" ? true : undefined,
        aiCategory:
          aiFilter !== "all" && aiFilter !== "blocked" ? aiFilter : undefined,
        aiStatus: aiFilter === "blocked" ? "blocked_by_rule" : undefined,
        q: appliedQuery || undefined,
        sender: advancedFilters.sender.trim() || undefined,
        hasAttachment:
          advancedFilters.hasAttachment === "any"
            ? undefined
            : advancedFilters.hasAttachment === "yes",
        ...bounds,
        searchScope: advancedFilters.searchScope,
        searchMode: advancedFilters.searchMode,
        sortBy: currentSortBy,
        page,
        pageSize,
        signal,
      });
      if (
        !signal?.aborted &&
        listGateRef.current.isLatestForView(
          ticket,
          expectedSignature,
          viewSignatureRef.current
        )
      ) {
        loadedViewRef.current = expectedSignature;
        lastListRefreshAtRef.current = Date.now();
        setMessages(res.items);
        setTotal(res.total);
        const visibleIds = new Set(res.items.map((item) => item.id));
        setSelectedIds((prev) => {
          const next = pruneSelectedIds(prev, visibleIds);
          return next.length === prev.length ? prev : next;
        });
      }
    } catch (err) {
      if (
        !quietly &&
        !signal?.aborted &&
        listGateRef.current.isLatestForView(
          ticket,
          expectedSignature,
          viewSignatureRef.current
        )
      ) {
        setBannerError(
          err instanceof Error ? err.message : "加载邮件列表失败"
        );
      }
    } finally {
      if (
        !signal?.aborted &&
        listGateRef.current.isLatestForView(
          ticket,
          expectedSignature,
          viewSignatureRef.current
        )
      ) {
        setLoadingList(false);
      }
    }
  }, [
    currentViewSignature,
    selectedAccountId,
    quickFilter,
    aiFilter,
    appliedQuery,
    advancedFilters,
    currentSortBy,
    page,
  ]);

  const loadCurrentMessagesRef = useRef(loadMessages);
  useEffect(() => {
    loadCurrentMessagesRef.current = loadMessages;
  }, [loadMessages]);

  useEffect(() => {
    if (!apiClient.session.getAccessToken()) {
      router.replace("/login");
      return;
    }
    const controller = new AbortController();
    void apiClient.getMe(controller.signal).then((me) => {
      if (!controller.signal.aborted) setProfile(me);
    }).catch(() => {});
    void apiClient.listAccounts().then((items) => {
      if (!controller.signal.aborted) setAccounts(items);
    }).catch(() => {});
    void loadStats(controller.signal);
    return () => controller.abort();
  }, [router, loadStats]);

  useEffect(() => {
    if (!apiClient.session.getAccessToken()) return;
    const controller = new AbortController();
    void loadMessages(false, controller.signal);
    return () => controller.abort();
  }, [loadMessages, listRefreshNonce]);

  const profileId = profile?.id;
  useEffect(() => {
    if (!profileId) return;
    const activity = apiClient.workspaceActivity();
    function discardSessionDraft() {
      setSessionEnded(true);
      setSavedDraft(null);
      setComposeInitial(null);
      setComposeOpen(false);
    }
    if (!activity.isCurrent()) discardSessionDraft();
    activity.signal.addEventListener("abort", discardSessionDraft, { once: true });
    return () => activity.signal.removeEventListener("abort", discardSessionDraft);
  }, [profileId]);

  const hasDraft = !!savedDraft;
  useEffect(() => {
    if (!hasDraft) return;
    const activity = apiClient.workspaceActivity();
    function warnBeforeRefresh(event: BeforeUnloadEvent) {
      if (!activity.isCurrent()) return;
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", warnBeforeRefresh);
    return () => window.removeEventListener("beforeunload", warnBeforeRefresh);
  }, [hasDraft]);

  useEffect(() => {
    if (!profileId) return;
    const controller = new AbortController();
    const { signal } = controller;
    const workspaceActivity = apiClient.workspaceActivity();
    let refreshTimer: number | undefined;
    let incomingMailCount = 0;
    let refreshOpenMail = false;
    let hasOpenedOnce = false;
    const analyzedMessages = new Set<string>();

    /** 关闭尚未执行的旧工作区刷新，也丢弃延期显示的通知。 */
    function cancelRefresh() {
      if (refreshTimer !== undefined) window.clearTimeout(refreshTimer);
      refreshTimer = undefined;
    }

    function refreshInbox() {
      /** 将同一时间窗口内的通知合并，并读取刷新时仍选中的邮件。 */
      refreshTimer = undefined;
      if (signal.aborted || !workspaceActivity.isCurrent()) return;
      void loadCurrentMessagesRef.current(true, signal);
      void loadStats(signal);
      if (incomingMailCount > 0) {
        const received = incomingMailCount;
        setNewMailCount((count) => count + received);
        incomingMailCount = 0;
      }
      const selectedId = selectedMessageIdRef.current;
      if (selectedId && (refreshOpenMail || analyzedMessages.has(selectedId))) {
        setAiRefreshTarget({ id: selectedId });
      }
      analyzedMessages.clear();
      refreshOpenMail = false;
    }

    function scheduleRefresh() {
      /** 合并短时间内的收信和分析事件，限制列表查询频率。 */
      if (signal.aborted || !workspaceActivity.isCurrent()) return;
      cancelRefresh();
      refreshTimer = window.setTimeout(refreshInbox, MAIL_REFRESH_DEBOUNCE_MS);
    }

    function refreshAfterVisibilityChange() {
      /** 标签页长时间离开后补齐可能错过的收信或分析通知。 */
      if (
        document.visibilityState === "visible" &&
        Date.now() - lastListRefreshAtRef.current > VISIBILITY_REFRESH_INTERVAL_MS
      ) {
        refreshOpenMail = true;
        scheduleRefresh();
      }
    }

    void apiClient.subscribeWorkspaceEvents({
      signal,
      onOpen: () => {
        if (!hasOpenedOnce) {
          hasOpenedOnce = true;
          return;
        }
        refreshOpenMail = true;
        scheduleRefresh();
      },
      onEvent: (event) => {
        if (event.type === "mail.synced" && event.data.saved_count > 0) {
          incomingMailCount += event.data.saved_count;
          scheduleRefresh();
        } else if (event.type === "ai.analyzed") {
          analyzedMessages.add(event.data.message_id);
          scheduleRefresh();
        } else if (event.type === "sync.status") {
          const { account_id, run_id, status, progress, timestamp } = event.data;
          setActiveRuns((runs) => {
            const matched = runs.some((run) => run.id === run_id || run.account_id === account_id);
            if (matched) {
              return runs.map((run) =>
                run.id === run_id || run.account_id === account_id
                  ? {
                      ...run,
                      id: run_id,
                      status,
                      progress,
                      finished_at: isTerminalSyncStatus(status) ? timestamp : null,
                    }
                  : run
              );
            }
            if (isTerminalSyncStatus(status)) return runs;
            return [
              ...runs,
              {
                id: run_id,
                workspace_id: apiClient.session.getWorkspaceId() ?? "",
                account_id,
                mode: "incremental",
                status,
                progress,
                error_code: null,
                created_at: timestamp,
                finished_at: null,
              },
            ];
          });
          if (isTerminalSyncStatus(status)) {
            void apiClient.listAccounts().then((items) => {
              if (!signal.aborted && workspaceActivity.isCurrent()) {
                setAccounts(items);
              }
            }).catch(() => {});
          }
        }
      },
    }).catch(() => {});
    document.addEventListener("visibilitychange", refreshAfterVisibilityChange);
    workspaceActivity.signal.addEventListener("abort", cancelRefresh, { once: true });
    return () => {
      controller.abort();
      cancelRefresh();
      workspaceActivity.signal.removeEventListener("abort", cancelRefresh);
      document.removeEventListener("visibilitychange", refreshAfterVisibilityChange);
    };
  }, [profileId, loadStats]);

  useEffect(() => {
    if (loadingDetail || !aiRefreshTarget || aiRefreshTarget.id !== selectedMessageId) return;
    const controller = new AbortController();
    const currentTarget = aiRefreshTarget;
    const messageId = currentTarget.id;
    void apiClient.getMessageDetail(messageId, controller.signal).then((latest) => {
      if (controller.signal.aborted || selectedMessageIdRef.current !== messageId) return;
      setDetail((current) => current?.id === messageId ? {
        ...current,
        ai_category: latest.ai_category,
        ai_summary: latest.ai_summary,
        ai_status: latest.ai_status,
        ai_action_items: latest.ai_action_items,
        ai_model_name: latest.ai_model_name,
      } : current);
    }).catch(() => {}).finally(() => {
      if (!controller.signal.aborted) {
        setAiRefreshTarget((prev) => (prev === currentTarget ? null : prev));
      }
    });
    return () => controller.abort();
  }, [aiRefreshTarget, loadingDetail, selectedMessageId]);

  const pendingRunIds = activeRuns
    .filter((run) => !isTerminalSyncStatus(run.status))
    .map((run) => run.id)
    .join(",");
  useEffect(() => {
    if (!pendingRunIds) return;
    const controller = new AbortController();
    const runIds = pendingRunIds.split(",");
    let timer: number;

    async function pollRuns() {
      /** 为手动同步保留完整任务状态，并在 SSE 暂不可用时补齐列表。 */
      const results = await Promise.allSettled(runIds.map((id) => apiClient.getSyncRun(id)));
      if (controller.signal.aborted) return;
      const snapshots = results.flatMap((result) => result.status === "fulfilled" ? [result.value] : []);
      const byId = new Map(snapshots.map((snapshot) => [snapshot.id, snapshot]));
      setActiveRuns((runs) => runs.map((run) => byId.get(run.id) ?? run));
      if (snapshots.some((run) => isTerminalSyncStatus(run.status))) {
        void loadCurrentMessagesRef.current(true);
        void loadStats();
      }
      timer = window.setTimeout(pollRuns, 1500);
    }

    timer = window.setTimeout(pollRuns, 1500);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [pendingRunIds, loadStats]);

  async function handleSelectMessage(item: MailMessageListItem) {
    const ticket = detailGateRef.current.next();
    setAiRefreshTarget(null);
    setSelectedMessageId(item.id);
    setLoadingDetail(true);
    try {
      let full = await apiClient.getMessageDetail(item.id);
      if (!full.is_read && !full.deleted_at && detailGateRef.current.isLatest(ticket)) {
        full = await apiClient.updateMessageFlags(item.id, { is_read: true });
        setMessages((prev) =>
          prev.map((m) => (m.id === item.id ? { ...m, is_read: true } : m))
        );
        void loadCurrentMessagesRef.current(true);
        void loadStats();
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
    const targetId = detail.id;
    try {
      const updated = await apiClient.updateMessageFlags(targetId, {
        [field]: nextVal,
      });
      const value = updated[field];
      setDetail((current) => current?.id === targetId ? { ...current, [field]: value } : current);
      setMessages((prev) =>
        prev.map((m) =>
          m.id === targetId ? { ...m, [field]: value } : m
        )
      );
      void loadCurrentMessagesRef.current(true);
      void loadStats();
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "更新状态失败");
    }
  }

  async function handleBatchAction(
    targetIds: string[],
    action: BatchMailAction
  ) {
    if (targetIds.length === 0 || batchBusy) return;
    const startedSignature = viewSignatureRef.current;
    setBatchBusy(true);
    setBannerError(null);
    setBannerSuccess(null);
    try {
      const res = await apiClient.batchMailAction({
        message_ids: targetIds,
        action,
      });
      const actionLabels: Record<BatchMailAction, string> = {
        mark_read: "标记为已读",
        mark_unread: "标记为未读",
        star: "添加星标",
        unstar: "取消星标",
        move_to_trash: "移入回收站",
        restore_from_trash: "恢复至收件箱",
      };
      setBannerSuccess(
        `已完成「${actionLabels[action]}」（生效 ${res.affected_count} 封）`
      );
      if (isViewUnchanged(startedSignature, viewSignatureRef.current)) {
        setSelectedIds([]);
      }
      if (
        (action === "move_to_trash" || action === "restore_from_trash") &&
        selectedMessageIdRef.current &&
        targetIds.includes(selectedMessageIdRef.current)
      ) {
        setSelectedMessageId(null);
        setDetail(null);
      }
      requestLatestListRefresh();
      void loadStats();
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "批量操作失败");
    } finally {
      setBatchBusy(false);
    }
  }

  function handleToggleSelectOne(messageId: string) {
    setSelectedIds((prev) =>
      prev.includes(messageId)
        ? prev.filter((id) => id !== messageId)
        : [...prev, messageId]
    );
  }

  function handleToggleSelectAllOnPage() {
    if (messages.length === 0) return;
    const allOnPageSelected = messages.every((m) => selectedIds.includes(m.id));
    if (allOnPageSelected) {
      setSelectedIds([]);
    } else {
      setSelectedIds(messages.map((m) => m.id));
    }
  }

  function handleOpenDeleteApprovalForIds(ids: string[]) {
    if (ids.length === 0) return;
    const targets: DeleteTargetPreview[] = [];
    for (const id of ids) {
      const fromList = messages.find((m) => m.id === id);
      if (fromList) {
        targets.push({
          id: fromList.id,
          subject: fromList.subject,
          sender: fromList.sender,
          received_at: fromList.received_at,
        });
      } else if (detail && detail.id === id) {
        targets.push({
          id: detail.id,
          subject: detail.subject,
          sender: detail.sender,
          received_at: detail.received_at,
        });
      }
    }
    if (targets.length > 0) {
      setDeleteTargets(targets);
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
      if (aiFilterRef.current !== "all") {
        requestLatestListRefresh();
      }
    } catch (err) {
      if (selectedMessageIdRef.current === targetId) {
        setBannerError(err instanceof Error ? err.message : "重新分析失败");
      }
    } finally {
      setReanalyzingMessageId((curr) => (curr === targetId ? null : curr));
    }
  }

  /** 提交单账号同步，保留同时运行的其他账号及其进度。 */
  async function handleAccountSync(accountId: string) {
    setBannerError(null);
    if (!accounts.some((account) => account.id === accountId && account.connection_status === "connected")) {
      router.push("/accounts");
      return;
    }

    setSyncAccountsSubmitting((ids) => [...ids, accountId]);
    try {
      const run = await apiClient.triggerSync(accountId, "auto");
      setActiveRuns((runs) => [...runs.filter((item) => item.account_id !== accountId), run]);
      setSyncBannerOpen(true);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "触发同步失败");
    } finally {
      setSyncAccountsSubmitting((ids) => ids.filter((id) => id !== accountId));
    }
  }

  /** 提交全部已连接邮箱的同步，并反馈跳过的任务数量。 */
  async function handleSyncAll() {
    setBannerError(null);
    if (!accounts.some((account) => account.connection_status === "connected")) {
      router.push("/accounts");
      return;
    }
    setSyncAllSubmitting(true);
    try {
      const { triggered, skipped } = await apiClient.triggerAllSync();
      if (triggered.length) {
        const triggeredAccounts = new Set(triggered.map((run) => run.account_id));
        setActiveRuns((runs) => [
          ...runs.filter((run) => !triggeredAccounts.has(run.account_id) && !isTerminalSyncStatus(run.status)),
          ...triggered,
        ]);
        setSyncBannerOpen(true);
      }
      if (skipped.length) {
        setBannerSuccess(`已提交 ${triggered.length} 个邮箱的同步，跳过 ${skipped.length} 个已有任务或暂不可用的邮箱。`);
      } else if (!triggered.length) {
        setBannerSuccess("当前没有可同步的邮箱。");
      }
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "全部邮箱同步提交失败");
    } finally {
      setSyncAllSubmitting(false);
    }
  }

  /** 应用收件箱或助手的查询，清除文本时恢复关键词模式并保留其他筛选。 */
  function applyMailSearch(query: string, filters: AdvancedFilterState) {
    setSearchInput(query);
    setAppliedQuery(query);
    setAdvancedFilters(
      !query.trim() && filters.searchMode === "semantic"
        ? { ...filters, searchMode: "keyword" }
        : filters
    );
    setPage(1);
  }

  /** 提交搜索栏已经校验的查询。 */
  function handleSearchSubmit(e: FormEvent) {
    e.preventDefault();
    applyMailSearch(searchInput.trim(), advancedFilters);
  }

  /** 让悬浮窗、收件箱与恢复草稿共享同一编辑器，换信时先处理现有草稿。 */
  function openDraft(action: Exclude<AssistantAction, "search">, instruction: string) {
    if (sessionEnded) return false;
    const selected = detail?.id === selectedMessageId && !loadingDetail && !detail.deleted_at ? detail : null;
    const disposition = draftDisposition(action, savedDraft, selected?.id ?? null);
    if (disposition === "select-message" || disposition === "select-draft") return false;
    if (disposition === "replace" && !window.confirm("已有一份未发送的草稿。放弃这份草稿并另起一封？")) return false;
    let initial: ComposeInitialValues;
    if (disposition === "resume" && savedDraft) {
      initial = { ...savedDraft };
    } else if (action === "reply" && selected) {
      initial = { accountId: selected.account_id, replyToMessageId: selected.id,
        to: extractReplyAddress(selected.sender), subject: buildReplySubject(selected.subject) };
    } else {
      initial = { accountId: selectedAccountId || undefined, to: explicitRecipient(instruction) };
    }
    if (instruction) initial.assistantInstruction = instruction;
    setComposeInitial(initial);
    setSavedDraft(initial);
    setComposeOpen(true);
    return true;
  }

  function handleLogout() {
    apiClient.logout();
    window.location.replace("/login");
  }

  const activeWorkspaceId = apiClient.session.getWorkspaceId();
  const activeWorkspace = activeWorkspaceId
    ? profile?.workspaces.find(({ id }) => id === activeWorkspaceId)
    : profile?.workspaces[0];
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const syncingAccountIds = new Set([
    ...syncAccountsSubmitting,
    ...activeRuns.filter((run) => !isTerminalSyncStatus(run.status)).map((run) => run.account_id),
  ]);
  const runningCount = activeRuns.filter((run) => !isTerminalSyncStatus(run.status)).length;
  const failedCount = activeRuns.filter((run) => run.status === "failed").length;
  const savedCount = activeRuns.reduce((sum, run) => sum + (run.progress?.saved ?? 0), 0);
  const isTrashView = quickFilter === "trash";
  const appliedTerms = advancedFilters.searchMode === "semantic"
    ? (appliedQuery ? [appliedQuery] : [])
    : splitSearchTerms(appliedQuery);
  const allOnPageSelected =
    messages.length > 0 && messages.every((m) => selectedIds.includes(m.id));
  const accountStatsMap = new Map(
    (mailStats?.by_account || []).map((item) => [item.account_id, item])
  );
  const accountsById = new Map(accounts.map((account) => [account.id, account]));

  const sidebarContent = (
    <div className="flex h-full flex-col justify-between p-4">
      <div className="space-y-5 overflow-y-auto pr-0.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <div className="btn-primary-glow flex h-9 w-9 items-center justify-center rounded-xl text-white">
              <Mail className="h-4 w-4" />
            </div>
            <div>
              <p className="text-sm font-semibold tracking-tight leading-none">
                AI Mail OS
              </p>
              <p className="mt-1 text-xs text-muted-foreground">
                {activeWorkspace?.name || "工作区"}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-1">
            <ThemeToggle />
            <button
              type="button"
              className="rounded-lg p-1 text-muted-foreground hover:text-foreground md:hidden"
              onClick={() => setMobileMenuOpen(false)}
              aria-label="关闭菜单"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <Button
            className="w-full"
            onClick={() => {
              setMobileMenuOpen(false);
              openDraft("compose", "");
            }}
          >
            <PenSquare className="h-3.5 w-3.5" />
            写邮件
          </Button>
          <Button
            variant="secondary"
            className="w-full"
            onClick={() => {
              setMobileMenuOpen(false);
              void handleSyncAll();
            }}
            disabled={syncAllSubmitting}
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${syncAllSubmitting ? "animate-spin" : ""}`}
            />
            {syncAllSubmitting ? "提交中…" : "全部同步"}
          </Button>
        </div>

        <nav className="space-y-1">
          <p className="px-2 pb-1 text-xs font-medium text-muted-foreground">
            收件视图
          </p>
          {(
            [
              {
                key: "all",
                label: "全部收件箱",
                icon: Inbox,
                badge: mailStats?.total,
              },
              {
                key: "unread",
                label: "未读邮件",
                icon: Mail,
                badge: mailStats?.unread,
              },
              {
                key: "starred",
                label: "星标收藏",
                icon: Star,
                badge: mailStats?.starred,
              },
              {
                key: "trash",
                label: "回收站",
                icon: Trash2,
                badge: mailStats?.trash,
              },
            ] as const
          ).map((item) => {
            const Icon = item.icon;
            const active = selectedAccountId === "" && quickFilter === item.key;
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => {
                  setSelectedAccountId("");
                  setQuickFilter(item.key);
                  setPage(1);
                  setMobileMenuOpen(false);
                }}
                className={`flex w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs font-medium transition-all ${
                  active
                    ? "bg-primary/15 font-semibold text-primary shadow-sm dark:bg-primary/25 dark:text-indigo-200"
                    : "text-foreground/85 hover:bg-white/45 dark:hover:bg-white/5"
                }`}
              >
                <span className="flex items-center gap-2.5">
                  <Icon className="h-4 w-4" />
                  {item.label}
                </span>
                {item.badge !== undefined && item.badge > 0 && (
                  <span className="rounded-full bg-background/70 px-1.5 py-0.5 text-[10px] font-semibold text-muted-foreground">
                    {item.badge}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        <div className="space-y-2">
          <div className="flex items-center justify-between px-2">
            <span className="text-xs font-medium text-muted-foreground">
              AI 智能分类
            </span>
            <Link
              href="/settings/ai-rules"
              className="text-xs font-medium text-primary hover:underline"
              onClick={() => setMobileMenuOpen(false)}
            >
              规则
            </Link>
          </div>
          <div className="flex flex-wrap gap-1.5 px-1">
            <button
              type="button"
              onClick={() => {
                setAiFilter("all");
                setPage(1);
                setMobileMenuOpen(false);
              }}
              className={`rounded-lg px-2.5 py-1 text-xs transition-all ${
                aiFilter === "all"
                  ? "bg-primary/15 font-semibold text-primary dark:bg-primary/25 dark:text-indigo-200"
                  : "glass-subcard text-muted-foreground hover:text-foreground"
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
                className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs transition-all ${
                  aiFilter === cat
                    ? "bg-primary/15 font-semibold text-primary dark:bg-primary/25 dark:text-indigo-200"
                    : "glass-subcard text-muted-foreground hover:text-foreground"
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
              className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs transition-all ${
                aiFilter === "blocked"
                  ? "glass-alert-warn font-semibold"
                  : "border border-amber-400/30 bg-amber-500/10 text-amber-800 hover:bg-amber-500/20 dark:text-amber-300"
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
              我的邮箱
            </span>
            <Link
              href="/accounts"
              className="text-xs font-medium text-primary hover:underline"
              onClick={() => setMobileMenuOpen(false)}
            >
              管理
            </Link>
          </div>

          {accounts.map((acc) => {
            const accStat = accountStatsMap.get(acc.id);
            const label = acc.display_name || acc.email_address;
            const provider = getProviderShortLabel(acc.provider);
            const connected = acc.connection_status === "connected";
            const syncing = syncingAccountIds.has(acc.id);
            return (
              <div
                key={acc.id}
                className={`flex items-center gap-0.5 rounded-xl pr-1 text-xs transition-all ${
                  selectedAccountId === acc.id
                    ? "bg-primary/12 font-semibold text-primary dark:bg-primary/20 dark:text-indigo-200"
                    : "hover:bg-white/45 dark:hover:bg-white/5"
                }`}
              >
                <button
                  type="button"
                  aria-pressed={selectedAccountId === acc.id}
                  title={acc.email_address}
                  className="flex min-w-0 flex-1 items-center gap-1.5 rounded-xl px-2.5 py-2 text-left"
                  onClick={() => {
                    setSelectedAccountId(acc.id);
                    setQuickFilter("all");
                    setPage(1);
                    setMobileMenuOpen(false);
                  }}
                >
                  <span
                    aria-hidden="true"
                    className={`h-2 w-2 shrink-0 rounded-full border border-current ${getAccountColorClasses(acc.color_tag)}`}
                  />
                  <span className="min-w-0 flex-1 truncate">{label}</span>
                  {acc.connection_status === "reauth_required" ? (
                    <span className="shrink-0 rounded-full bg-destructive/15 px-1.5 text-[10px] font-semibold text-destructive">
                      需重授权
                    </span>
                  ) : (
                    <span className="shrink-0 text-[10px] text-muted-foreground">
                      {provider}
                    </span>
                  )}
                  {accStat && accStat.unread > 0 && (
                    <span
                      aria-label={`${accStat.unread} 封未读`}
                      className="shrink-0 rounded-full bg-primary/15 px-1.5 text-[10px] font-semibold text-primary"
                    >
                      {accStat.unread}
                    </span>
                  )}
                </button>
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  className="h-7 w-7 shrink-0"
                  aria-label={`${syncing ? "正在同步" : "同步"} ${label}`}
                  title={connected ? `同步 ${acc.email_address}` : "邮箱连接已断开"}
                  disabled={!connected || syncing}
                  onClick={() => void handleAccountSync(acc.id)}
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
                </Button>
              </div>
            );
          })}

          {accounts.length === 0 && (
            <Link href="/accounts" className="block pt-1">
              <Button variant="outline" size="sm" className="w-full text-xs">
                <PlusCircle className="h-3.5 w-3.5" />
                绑定邮箱账号
              </Button>
            </Link>
          )}
        </div>
      </div>

      <div className="space-y-1 border-t border-border/50 pt-3">
        <Link href="/approvals" className="block">
          <Button variant="ghost" size="sm" className="w-full justify-start">
            <ClipboardCheck className="h-4 w-4" />
            高危审批中心
          </Button>
        </Link>
        <Link href="/settings/ai-rules" className="block">
          <Button variant="ghost" size="sm" className="w-full justify-start">
            <ShieldAlert className="h-4 w-4" />
            AI 敏感拦截规则
          </Button>
        </Link>
        <Link href="/accounts" className="block">
          <Button variant="ghost" size="sm" className="w-full justify-start">
            <Settings2 className="h-4 w-4" />
            邮箱账号与授权码
          </Button>
        </Link>
      </div>
    </div>
  );

  const detailAvatar = detail
    ? getSenderInitialAndGradient(detail.sender)
    : null;

  return (
    <div className="flex h-screen gap-3 overflow-hidden p-2 sm:p-3.5">
      {/* 1. 桌面端悬浮导航岛 */}
      <aside className="glass-island hidden w-64 shrink-0 overflow-hidden rounded-2xl md:block">
        {sidebarContent}
      </aside>

      {/* 移动端抽屉侧边栏 */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-50 flex p-2 md:hidden">
          <div className="glass-dialog w-72 overflow-hidden rounded-2xl">
            {sidebarContent}
          </div>
          <div
            className="flex-1 bg-slate-950/40 backdrop-blur-xs"
            onClick={() => setMobileMenuOpen(false)}
          />
        </div>
      )}

      {/* 右侧工作空间（包含顶部状态横幅 + 悬浮双岛：列表岛与阅读岛） */}
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <header className="flex min-w-0 justify-end">
          <UserMenu profile={profile} onLogout={handleLogout} />
        </header>
        {/* 同步进度、成功或错误横幅（仅在存在通知时悬浮显示） */}
        {syncBannerOpen && activeRuns.length > 0 && (
          <div className="glass-island flex items-center justify-between rounded-2xl px-4 py-2 text-xs">
            <span role="status">
              {runningCount > 0
                ? `正在同步 ${runningCount} 个邮箱，已入库 ${savedCount} 封`
                : `同步结束，已入库 ${savedCount} 封`}
              {failedCount > 0 && ` · ${failedCount} 个邮箱同步中断，下次将从断点续传`}
            </span>
            <button
              type="button"
              className="text-muted-foreground hover:text-foreground"
              onClick={() => setSyncBannerOpen(false)}
            >
              关闭
            </button>
          </div>
        )}

        {newMailCount > 0 && (
          <div className="glass-alert-ok flex items-center justify-between rounded-2xl px-4 py-2 text-xs">
            <span role="status">刚刚收到 {newMailCount} 封新邮件</span>
            <button type="button" aria-label="关闭新邮件提示" onClick={() => setNewMailCount(0)}>
              关闭
            </button>
          </div>
        )}

        {bannerSuccess && (
          <div className="glass-alert-ok flex items-center justify-between rounded-2xl px-4 py-2 text-xs backdrop-blur-md">
            <span>{bannerSuccess}</span>
            <button type="button" onClick={() => setBannerSuccess(null)}>
              关闭
            </button>
          </div>
        )}

        {bannerError && (
          <div
            role="alert"
            className="glass-alert-err flex items-center justify-between rounded-2xl px-4 py-2 text-xs backdrop-blur-md"
          >
            <span>{bannerError}</span>
            <button type="button" onClick={() => setBannerError(null)}>
              关闭
            </button>
          </div>
        )}

        {/* 悬浮双岛：中间邮件列表岛 + 右侧详情阅读岛 */}
        <div className="flex min-h-0 flex-1 gap-3">
          {/* 2. 中间邮件列表悬浮岛 */}
          <section
            className={`glass-island w-full shrink-0 flex-col overflow-hidden rounded-2xl md:w-96 lg:w-[410px] ${
              selectedMessageId ? "hidden md:flex" : "flex"
            }`}
          >
            {/* 搜索头与高级筛选 + 批量操作栏 */}
            <div className="space-y-2.5 border-b border-border/50 p-3">
              <AdvancedSearchPanel
                key={activeWorkspaceId ?? ""}
                searchInput={searchInput}
                onSearchInputChange={setSearchInput}
                appliedQuery={appliedQuery}
                filters={advancedFilters}
                onFiltersChange={(next) => {
                  setAdvancedFilters(next);
                  setPage(1);
                }}
                onSubmit={handleSearchSubmit}
                onResetAll={() => {
                  setSearchInput("");
                  setAppliedQuery("");
                  setAdvancedFilters(DEFAULT_ADVANCED_FILTERS);
                  setPage(1);
                }}
                onOpenMobileMenu={() => setMobileMenuOpen(true)}
              />

              {selectedIds.length > 0 && (
                <div className="glass-subcard flex flex-wrap items-center justify-between gap-1.5 rounded-xl px-2.5 py-2 text-xs">
                  <span className="font-medium text-foreground">
                    已选 {selectedIds.length} 封
                  </span>
                  <div className="flex flex-wrap items-center gap-1">
                    {isTrashView ? (
                      <>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-xs"
                          disabled={batchBusy}
                          onClick={() =>
                            void handleBatchAction(
                              selectedIds,
                              "restore_from_trash"
                            )
                          }
                        >
                          <RotateCcw className="h-3 w-3" />
                          恢复
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="destructive"
                          className="h-7 px-2 text-xs"
                          disabled={batchBusy}
                          onClick={() =>
                            handleOpenDeleteApprovalForIds(selectedIds)
                          }
                        >
                          <Trash2 className="h-3 w-3" />
                          永久删除
                        </Button>
                      </>
                    ) : (
                      <>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-xs"
                          disabled={batchBusy}
                          onClick={() =>
                            void handleBatchAction(selectedIds, "mark_read")
                          }
                        >
                          已读
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-xs"
                          disabled={batchBusy}
                          onClick={() =>
                            void handleBatchAction(selectedIds, "mark_unread")
                          }
                        >
                          未读
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-xs"
                          disabled={batchBusy}
                          onClick={() =>
                            void handleBatchAction(selectedIds, "star")
                          }
                        >
                          星标
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="destructive"
                          className="h-7 px-2 text-xs"
                          disabled={batchBusy}
                          onClick={() =>
                            void handleBatchAction(selectedIds, "move_to_trash")
                          }
                        >
                          <Trash2 className="h-3 w-3" />
                          回收站
                        </Button>
                      </>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-7 px-1.5 text-xs"
                      onClick={() => setSelectedIds([])}
                    >
                      取消
                    </Button>
                  </div>
                </div>
              )}

              <div className="flex items-center justify-between px-1 text-xs text-muted-foreground">
                <label className="inline-flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    className="h-3.5 w-3.5 rounded border-border"
                    checked={allOnPageSelected}
                    disabled={messages.length === 0}
                    onChange={handleToggleSelectAllOnPage}
                    aria-label="全选当前页邮件"
                  />
                  <span>
                    {isTrashView ? "回收站" : "共"} {total} 封邮件
                  </span>
                </label>
                <div className="flex items-center gap-1">
                  <Button
                    variant="ghost"
                    size="icon"
                    className="h-6 w-6"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                    aria-label="上一页"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                  </Button>
                  <span>
                    {page} / {totalPages}
                  </span>
                  <Button
                    variant="ghost"
                    size="icon"
                    className="h-6 w-6"
                    disabled={page >= totalPages}
                    onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                    aria-label="下一页"
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>
            </div>

            {/* 邮件卡片列表 */}
            <div className="flex-1 space-y-2 overflow-y-auto p-2.5">
              {loadingList ? (
                <div className="p-8 text-center text-sm text-muted-foreground">
                  正在加载{isTrashView ? "回收站" : "收件箱"}…
                </div>
              ) : messages.length === 0 ? (
                <div className="space-y-3 p-8 text-center text-sm text-muted-foreground">
                  <p>
                    {isTrashView
                      ? "回收站当前为空"
                      : "暂无符合条件的邮件"}
                  </p>
                  {!isTrashView &&
                    (accounts.length === 0 ? (
                      <Link href="/accounts">
                        <Button size="sm" variant="outline">
                          前往绑定邮箱账号
                        </Button>
                      </Link>
                    ) : (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() =>
                          void (selectedAccountId ? handleAccountSync(selectedAccountId) : handleSyncAll())
                        }
                        disabled={syncAllSubmitting || syncingAccountIds.has(selectedAccountId)}
                      >
                        立即同步邮件
                      </Button>
                    ))}
                </div>
              ) : (
                messages.map((msg) => {
                  const selected = msg.id === selectedMessageId;
                  const checked = selectedIds.includes(msg.id);
                  const avatar = getSenderInitialAndGradient(msg.sender);
                  const account = accountsById.get(msg.account_id);
                  const accountEmail = msg.account_email ?? account?.email_address;
                  const accountLabel = msg.account_display_name ?? msg.account_email ??
                    account?.display_name ?? accountEmail;
                  const colorTag = msg.account_color_tag === undefined ? account?.color_tag : msg.account_color_tag;
                  const showAccount = !selectedAccountId && Boolean(accountLabel);
                  const previewText = msg.match_excerpt?.text || (
                    msg.ai_status === "failed"
                      ? msg.snippet || msg.ai_summary || "(空正文)"
                      : msg.ai_summary || msg.snippet || "(空正文)");
                  return (
                    <div
                      key={msg.id}
                      className={`relative flex items-start gap-2 rounded-xl border p-3 transition-all ${
                        selected
                          ? "border-primary/35 bg-white/85 shadow-md dark:border-indigo-400/35 dark:bg-indigo-500/15"
                          : checked
                            ? "border-primary/25 bg-primary/5 dark:bg-indigo-500/10"
                            : "border-transparent hover:border-white/50 hover:bg-white/45 dark:hover:border-white/10 dark:hover:bg-white/5"
                      }`}
                    >
                      {selected && (
                        <span className="btn-primary-glow absolute bottom-2.5 left-0 top-2.5 w-1 rounded-r-full" />
                      )}

                      <input
                        type="checkbox"
                        className="mt-1 h-3.5 w-3.5 shrink-0 cursor-pointer rounded border-border"
                        checked={checked}
                        onChange={() => handleToggleSelectOne(msg.id)}
                        aria-label={`选择邮件 ${msg.subject || "(无主题)"}`}
                      />

                      <button
                        type="button"
                        onClick={() => void handleSelectMessage(msg)}
                        className="min-w-0 flex-1 space-y-1.5 text-left"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex min-w-0 items-center gap-2">
                            <span
                              className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br ${avatar.gradient} text-xs font-bold text-white shadow-xs`}
                            >
                              {avatar.initial}
                            </span>
                            <span
                              className={`truncate text-xs ${
                                msg.is_read
                                  ? "font-medium text-foreground/90"
                                  : "font-semibold text-foreground"
                              }`}
                            >
                              <HighlightedText
                                text={msg.sender}
                                terms={appliedTerms}
                              />
                            </span>
                            {!msg.is_read && (
                              <span
                                className="h-2 w-2 shrink-0 rounded-full bg-primary shadow-[0_0_8px_rgba(59,130,246,0.6)]"
                                title="未读"
                              />
                            )}
                          </div>
                          <span className="shrink-0 text-[11px] text-muted-foreground">
                            {formatMailDate(msg.received_at)}
                          </span>
                        </div>

                        <div className="flex items-center justify-between gap-2">
                          <p
                            className={`truncate text-sm ${
                              msg.is_read
                                ? "text-foreground/90"
                                : "font-semibold"
                            }`}
                          >
                            <HighlightedText
                              text={msg.subject || "(无主题)"}
                              terms={appliedTerms}
                            />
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

                        {(showAccount || msg.ai_category ||
                          msg.ai_status === "blocked_by_rule" ||
                          msg.ai_status === "failed") && (
                          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                            {showAccount && (
                              <span
                                title={accountEmail}
                                className={`max-w-full truncate rounded-full px-2 py-0.5 text-[10px] font-medium ${getAccountColorClasses(colorTag)}`}
                              >
                                {accountLabel}
                              </span>
                            )}
                            {msg.ai_category && (
                              <Badge variant="default">{msg.ai_category}</Badge>
                            )}
                            {msg.ai_status === "blocked_by_rule" && (
                              <Badge variant="warning">
                                <ShieldAlert className="mr-1 h-3 w-3" />
                                安全规则拦截
                              </Badge>
                            )}
                            {msg.ai_status === "failed" && (
                              <Badge variant="outline">AI 待重试</Badge>
                            )}
                          </div>
                        )}

                        <p className="line-clamp-2 text-xs leading-relaxed text-muted-foreground">
                          {msg.match_excerpt?.source === "ai" && "AI 摘要 · "}
                          <HighlightedText
                            text={previewText}
                            terms={appliedTerms}
                            matchedTerm={msg.match_excerpt?.matched_term}
                          />
                        </p>
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </section>

          {/* 3. 右侧邮件阅读与 AI 面板悬浮岛 */}
          <section
            className={`glass-island min-w-0 flex-1 flex-col overflow-hidden rounded-2xl ${
              selectedMessageId ? "flex" : "hidden md:flex"
            }`}
          >
            {!selectedMessageId ? (
              <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
                <div className="glass-subcard flex h-12 w-12 items-center justify-center rounded-2xl text-primary">
                  <Sparkles className="h-6 w-6" />
                </div>
                <div className="space-y-1">
                  <p className="text-sm font-medium text-foreground">
                    选择一封邮件开始阅读
                  </p>
                  <p className="text-xs text-muted-foreground">
                    支持查看纯文本原文、AI 一句话摘要、待办提取与安全回复拟稿
                  </p>
                </div>
              </div>
            ) : loadingDetail || !detail ? (
              <div className="flex flex-1 items-center justify-center p-8 text-sm text-muted-foreground">
                正在读取邮件内容…
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col">
                {/* 详情操作顶栏 */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/50 px-4 py-3 sm:px-5">
                  <div className="flex items-center gap-2">
                    <Button
                      variant="ghost"
                      size="sm"
                      className="md:hidden"
                      onClick={() => setSelectedMessageId(null)}
                    >
                      <ArrowLeft className="h-4 w-4" />
                      返回
                    </Button>
                    <span className="hidden text-xs text-muted-foreground sm:inline">
                      {detail.folder_name || "INBOX"}
                      {detail.account_email ? ` · ${detail.account_email}` : ""}
                    </span>
                  </div>

                  <div className="ml-auto flex flex-wrap items-center gap-2">
                    {detail.deleted_at ? (
                      <>
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={batchBusy}
                          onClick={() =>
                            void handleBatchAction(
                              [detail.id],
                              "restore_from_trash"
                            )
                          }
                        >
                          <RotateCcw className="h-3.5 w-3.5" />
                          恢复至收件箱
                        </Button>
                        <Button
                          variant="destructive"
                          size="sm"
                          disabled={batchBusy}
                          onClick={() =>
                            handleOpenDeleteApprovalForIds([detail.id])
                          }
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          永久删除
                        </Button>
                      </>
                    ) : (
                      <>
                        <Button
                          size="sm"
                          onClick={() => openDraft("reply", "")}
                        >
                          <Reply className="h-3.5 w-3.5" />
                          回复并拟稿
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
                            void handleToggleFlag(
                              "is_starred",
                              !detail.is_starred
                            )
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
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={batchBusy}
                          onClick={() =>
                            void handleBatchAction([detail.id], "move_to_trash")
                          }
                        >
                          <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                          回收站
                        </Button>
                      </>
                    )}
                  </div>
                </div>

                {detail.deleted_at && (
                  <div className="border-b border-amber-500/20 bg-amber-500/10 px-4 py-2 text-xs text-amber-900 dark:text-amber-200 sm:px-5">
                    该邮件已于 {formatMailDate(detail.deleted_at)}{" "}
                    移入本地回收站（未改动远端服务器），可随时恢复或经人工二次确认永久删除。
                  </div>
                )}

                {/* 邮件头、AI 微光整理卡、附件区与纯文本正文 */}
                <div className="flex-1 space-y-4 overflow-y-auto p-4 sm:p-6">
                  <div className="flex items-start gap-3.5 border-b border-border/50 pb-4">
                    {detailAvatar && (
                      <div
                        className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br ${detailAvatar.gradient} text-sm font-bold text-white shadow-md`}
                      >
                        {detailAvatar.initial}
                      </div>
                    )}
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <h2 className="text-lg font-semibold leading-snug break-words">
                        {detail.subject || "(无主题)"}
                      </h2>
                      <div className="space-y-0.5 text-xs text-muted-foreground">
                        <p className="break-all">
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
                        </p>
                      </div>
                    </div>
                  </div>

                  {/* AI 微光整理卡片 */}
                  <div className="glass-ai-card space-y-3 rounded-2xl p-4 shadow-sm">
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
                            已由本地安全规则拦截（零云端外发）
                          </Badge>
                        )}
                        {detail.ai_status === "failed" && (
                          <Badge variant="outline">
                            <AlertTriangle className="mr-1 h-3 w-3 text-amber-500" />
                            分析未完成
                          </Badge>
                        )}
                        {detail.ai_model_name &&
                          detail.ai_model_name !== "local_rule_engine" && (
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
                      <p className="text-sm leading-relaxed text-foreground/95">
                        {detail.ai_summary}
                      </p>
                    ) : (
                      <p className="text-xs text-muted-foreground">
                        该邮件尚未生成 AI 摘要，可点击右侧「重新分析」立即触发。
                      </p>
                    )}

                    {detail.ai_action_items &&
                      detail.ai_action_items.length > 0 && (
                        <div className="space-y-2 border-t border-border/50 pt-3">
                          <p className="text-xs font-medium text-muted-foreground">
                            提取待办清单（{detail.ai_action_items.length} 项）
                          </p>
                          <ul className="space-y-1.5">
                            {detail.ai_action_items.map((item, idx) => {
                              const todoKey = `${detail.id}:${idx}`;
                              const checked = Boolean(checkedTodoKeys[todoKey]);
                              return (
                                <li key={`${item.title}-${idx}`}>
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setCheckedTodoKeys((prev) => ({
                                        ...prev,
                                        [todoKey]: !checked,
                                      }))
                                    }
                                    className="glass-subcard flex w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-left text-xs transition-all hover:brightness-105"
                                  >
                                    <span
                                      className={`inline-flex items-start gap-2 ${
                                        checked
                                          ? "line-through text-muted-foreground"
                                          : "font-medium text-foreground"
                                      }`}
                                    >
                                      <CheckSquare className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" />
                                      <span>{item.title}</span>
                                    </span>
                                    {item.due_hint && (
                                      <Badge
                                        variant="default"
                                        className="shrink-0"
                                      >
                                        {item.due_hint}
                                      </Badge>
                                    )}
                                  </button>
                                </li>
                              );
                            })}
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
                            className="glass-subcard flex items-center justify-between gap-3 rounded-xl px-3.5 py-2.5 text-xs"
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

                  <article className="glass-subcard rounded-2xl p-4 sm:p-5 shadow-xs">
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

      {profile && !sessionEnded && <MailAssistant
        key={`${profile.id}/${activeWorkspace?.id}`}
        obscured={composeOpen || deleteTargets !== null || mobileMenuOpen}
        query={appliedQuery} filters={advancedFilters} messages={messages}
        loading={loadingList || loadedViewRef.current !== currentViewSignature}
        error={bannerError} total={total} page={page} pages={totalPages}
        selected={!loadingDetail && detail?.id === selectedMessageId ? detail : null}
        hasDraft={hasDraft}
        onSearch={applyMailSearch}
        onSelect={(message) => void handleSelectMessage(message)}
        onUnselect={() => {
          detailGateRef.current.next(); setDetail(null); setSelectedMessageId(null); setLoadingDetail(false);
        }}
        onPage={setPage}
        onWrite={openDraft}
        onResumeDraft={() => openDraft("revise", "")}
      />}
      <ComposeMailModal
        open={composeOpen && !sessionEnded}
        accounts={accounts}
        initialValues={composeInitial}
        onDraftChange={setSavedDraft}
        onMinimize={() => setComposeOpen(false)}
        onClose={() => { setComposeOpen(false); setSavedDraft(null); setComposeInitial(null); }}
        onSentSuccess={(executed) => {
          setComposeOpen(false);
          setSavedDraft(null);
          setComposeInitial(null);
          const rcpts = (executed.payload.to_recipients || []).join(", ");
          setBannerSuccess(
            `邮件已通过人工二次确认并由 SMTP 成功发出（收件人：${rcpts}）`
          );
        }}
      />

      <DeleteApprovalConfirmModal
        open={deleteTargets !== null}
        targetMessages={deleteTargets || []}
        onClose={(statusMutated) => {
          setDeleteTargets(null);
          if (statusMutated) {
            requestLatestListRefresh();
            void loadStats();
          }
        }}
        onDeleted={(executed) => {
          const deletedIds = new Set(executed.payload.message_ids || []);
          setDeleteTargets(null);
          setSelectedIds((prev) => prev.filter((id) => !deletedIds.has(id)));
          if (
            selectedMessageIdRef.current &&
            deletedIds.has(selectedMessageIdRef.current)
          ) {
            setSelectedMessageId(null);
            setDetail(null);
          }
          setBannerSuccess(
            `已通过人工二次确认永久删除 ${executed.payload.deleted_count ?? deletedIds.size} 封邮件并写入防复活墓碑。`
          );
          requestLatestListRefresh();
          void loadStats();
        }}
        onRejected={() => {
          setDeleteTargets(null);
          setBannerSuccess("已取消并驳回永久删除审批单，邮件保留在回收站。");
        }}
      />
    </div>
  );
}
