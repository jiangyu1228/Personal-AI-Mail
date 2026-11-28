import type { AccountColorTag } from "./account-display.ts";
import { parseFilenameFromDisposition } from "./format.ts";
import { subscribeToWorkspaceEventStream } from "./workspace-events.ts";
import type { WorkspaceEventSubscriptionOptions } from "./workspace-events.ts";

export type { AccountColorTag } from "./account-display.ts";
export type { WorkspaceEvent } from "./workspace-events.ts";

export interface WorkspaceInfo {
  id: string;
  name: string;
  slug: string;
}

export interface UserProfile {
  id: string;
  email: string;
  full_name: string | null;
  is_active: boolean;
  is_superuser: boolean;
  workspaces: WorkspaceInfo[];
}

export interface EmailAccountItem {
  id: string;
  workspace_id: string;
  provider: string;
  email_address: string;
  auth_type: string;
  connection_status: "connected" | "disconnected" | string;
  ai_enabled: boolean;
  display_name?: string | null;
  color_tag?: AccountColorTag | null;
  is_default_sender?: boolean;
  initial_cutoff_at: string | null;
  last_synced_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MailFolderItem {
  id: string;
  account_id: string;
  remote_id: string;
  name: string;
  is_sync_enabled: boolean;
  created_at: string;
}

export interface SyncRunItem {
  id: string;
  workspace_id: string;
  account_id: string;
  mode: string;
  status: "pending" | "running" | "completed" | "failed" | string;
  progress: {
    total?: number;
    processed?: number;
    saved?: number;
  };
  error_code: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface AttachmentItem {
  id: string;
  message_id: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  checksum_sha256: string;
  is_inline: boolean;
  created_at: string;
}

export type MailSearchScope = "all" | "subject" | "sender" | "body" | "ai";
export type MailSortBy = "received_at_desc" | "received_at_asc";
export type BatchMailAction =
  | "mark_read"
  | "mark_unread"
  | "star"
  | "unstar"
  | "move_to_trash"
  | "restore_from_trash";

export interface BatchMailActionResult {
  action: BatchMailAction;
  affected_count: number;
  requested_count: number;
}

export interface AccountMailStat {
  account_id: string;
  total: number;
  unread: number;
}

export interface MailStats {
  total: number;
  unread: number;
  starred: number;
  trash: number;
  blocked_count: number;
  by_account: AccountMailStat[];
  by_ai_category: Record<string, number>;
}

export interface MailMessageListItem {
  id: string;
  account_id: string;
  account_email?: string | null;
  account_display_name?: string | null;
  account_color_tag?: AccountColorTag | null;
  account_provider?: string | null;
  folder_id: string | null;
  thread_id: string | null;
  subject: string;
  sender: string;
  snippet: string;
  received_at: string;
  is_read: boolean;
  is_starred: boolean;
  attachment_count: number;
  ai_category: string | null;
  ai_summary: string | null;
  ai_status: string | null;
  deleted_at?: string | null;
}

export interface MailMessagePage {
  items: MailMessageListItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface AIActionItem {
  title: string;
  due_hint: string | null;
}

export type AIRuleType =
  | "sender_blacklist"
  | "domain_blacklist"
  | "keyword_block";

export interface AIFilterRuleItem {
  id: string;
  workspace_id: string;
  rule_type: AIRuleType | string;
  pattern: string;
  is_enabled: boolean;
  description: string | null;
  created_at: string;
}

export interface AIAnalysisItem {
  id: string;
  workspace_id: string;
  message_id: string;
  category: string | null;
  summary: string | null;
  action_items: AIActionItem[];
  model_name: string | null;
  status: "pending" | "completed" | "blocked_by_rule" | "failed" | string;
  created_at: string;
  updated_at: string;
}

export interface ReplyDraftResult {
  subject: string;
  body_text: string;
  model_name: string;
}

export type ApprovalStatus =
  | "pending"
  | "approved"
  | "needs_reconciliation"
  | "rejected"
  | "executed"
  | "failed";

export type ReconcileResolution = "mark_executed" | "mark_failed";

export interface ApprovalCompletedRemoteBatch {
  account_id: string;
  folder_remote_id: string;
  uid_validity: number;
  uids: number[];
  moved_count: number;
}

export interface ApprovalExecutionInfo {
  attempt?: number;
  stage?:
    | "claimed"
    | "remote_io_started"
    | "remote_partial"
    | "local_cleanup"
    | "completed"
    | "failed"
    | string;
  started_at?: string;
  completed_remote_batches?: ApprovalCompletedRemoteBatch[];
}

export interface ApprovalReconcileFields {
  execution?: ApprovalExecutionInfo;
  reconciled_at?: string | null;
  reconcile_resolution?: ReconcileResolution | string | null;
  reconcile_note?: string | null;
}

export interface SendMailApprovalPayload {
  account_id?: string;
  account_email?: string;
  reply_to_message_id?: string | null;
  to_recipients?: string[];
  cc_recipients?: string[];
  subject?: string;
  body_text?: string;
  sent_message_id?: string | null;
  error_code?: string | null;
}

export interface DeleteMailApprovalMessageSummary {
  id: string;
  account_id?: string;
  account_email?: string | null;
  folder_remote_id?: string | null;
  remote_key?: string;
  subject?: string;
  sender?: string;
  received_at?: string;
  was_in_trash?: boolean;
}

export interface DeleteMailApprovalPayload {
  message_ids?: string[];
  messages?: DeleteMailApprovalMessageSummary[];
  sync_remote_trash?: boolean;
  deleted_count?: number;
  remote_trashed_count?: number;
  purged_files_count?: number;
  pending_purge_files_count?: number;
  error_code?: string | null;
}

export type ApprovalPayload = SendMailApprovalPayload &
  DeleteMailApprovalPayload &
  ApprovalReconcileFields;

export interface ApprovalItem {
  id: string;
  workspace_id: string;
  action_type: "send_mail" | "delete_mail" | string;
  status: ApprovalStatus | string;
  payload: ApprovalPayload;
  executed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MailMessageDetail {
  id: string;
  account_id: string;
  account_email: string | null;
  folder_id: string | null;
  folder_name: string | null;
  thread_id: string | null;
  internet_message_id: string | null;
  subject: string;
  sender: string;
  to_recipients: string[];
  cc_recipients: string[];
  body_text: string;
  received_at: string;
  is_read: boolean;
  is_starred: boolean;
  attachments: AttachmentItem[];
  ai_category: string | null;
  ai_summary: string | null;
  ai_status: string | null;
  ai_action_items?: AIActionItem[];
  ai_model_name?: string | null;
  deleted_at?: string | null;
}

export interface SessionStore {
  getAccessToken(): string | null;
  getRefreshToken(): string | null;
  getWorkspaceId(): string | null;
  setTokens(accessToken: string, refreshToken: string): void;
  setWorkspaceId(workspaceId: string): void;
  clear(): void;
}

export class MemorySessionStore implements SessionStore {
  private accessToken: string | null;
  private refreshToken: string | null;
  private workspaceId: string | null;

  constructor(init?: {
    accessToken?: string | null;
    refreshToken?: string | null;
    workspaceId?: string | null;
  }) {
    this.accessToken = init?.accessToken ?? null;
    this.refreshToken = init?.refreshToken ?? null;
    this.workspaceId = init?.workspaceId ?? null;
  }

  getAccessToken(): string | null {
    return this.accessToken;
  }
  getRefreshToken(): string | null {
    return this.refreshToken;
  }
  getWorkspaceId(): string | null {
    return this.workspaceId;
  }
  setTokens(accessToken: string, refreshToken: string): void {
    this.accessToken = accessToken;
    this.refreshToken = refreshToken;
  }
  setWorkspaceId(workspaceId: string): void {
    this.workspaceId = workspaceId;
  }
  clear(): void {
    this.accessToken = null;
    this.refreshToken = null;
    this.workspaceId = null;
  }
}

export class BrowserSessionStore implements SessionStore {
  private readonly accessKey = "mailos_access_token";
  private readonly refreshKey = "mailos_refresh_token";
  private readonly workspaceKey = "mailos_workspace_id";

  getAccessToken(): string | null {
    if (typeof window === "undefined") return null;
    return window.localStorage.getItem(this.accessKey);
  }
  getRefreshToken(): string | null {
    if (typeof window === "undefined") return null;
    return window.localStorage.getItem(this.refreshKey);
  }
  getWorkspaceId(): string | null {
    if (typeof window === "undefined") return null;
    return window.localStorage.getItem(this.workspaceKey);
  }
  setTokens(accessToken: string, refreshToken: string): void {
    if (typeof window === "undefined") return;
    window.localStorage.setItem(this.accessKey, accessToken);
    window.localStorage.setItem(this.refreshKey, refreshToken);
  }
  setWorkspaceId(workspaceId: string): void {
    if (typeof window === "undefined") return;
    window.localStorage.setItem(this.workspaceKey, workspaceId);
  }
  clear(): void {
    if (typeof window === "undefined") return;
    window.localStorage.removeItem(this.accessKey);
    window.localStorage.removeItem(this.refreshKey);
    window.localStorage.removeItem(this.workspaceKey);
  }
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(message: string, status: number, code = "api_error") {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
  }
}

/**
 * 创建统一后端 API 客户端：自动注入 JWT 与 X-Workspace-Id，支持 401 自动刷新令牌。
 */
type RefreshResult = "refreshed" | "denied" | "retry" | "superseded";

export function createApiClient(options?: {
  baseUrl?: string;
  sessionStore?: SessionStore;
  fetchImpl?: typeof fetch;
  onAuthExpired?: () => void;
}) {
  const baseUrl = (
    options?.baseUrl ||
    process.env.NEXT_PUBLIC_API_BASE_URL ||
    "http://localhost:8000"
  ).replace(/\/+$/, "");
  const store = options?.sessionStore ?? new BrowserSessionStore();
  const fetchFn = options?.fetchImpl ?? fetch;
  let sessionVersion = 0;
  let refreshPromise: Promise<RefreshResult> | null = null;

  /** 会话结束或被替换后，忽略旧请求迟到的刷新结果。 */
  function invalidatePendingRefresh(): void {
    sessionVersion += 1;
    refreshPromise = null;
  }

  /** 只有刷新令牌明确被拒绝时才结束会话，临时故障允许后续请求重试。 */
  async function tryRefresh(): Promise<RefreshResult> {
    if (refreshPromise) return refreshPromise;
    const refreshToken = store.getRefreshToken();
    if (!refreshToken) return "denied";
    const version = sessionVersion;

    const pending = (async (): Promise<RefreshResult> => {
      try {
        const resp = await fetchFn(`${baseUrl}/auth/refresh`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: refreshToken }),
        });
        if (!resp.ok) {
          void resp.body?.cancel().catch(() => undefined);
          return [400, 401, 403, 422].includes(resp.status) ? "denied" : "retry";
        }
        const data = (await resp.json()) as {
          access_token: string;
          refresh_token: string;
        };
        if (version !== sessionVersion || store.getRefreshToken() !== refreshToken) return "superseded";
        if (!data.access_token || !data.refresh_token) return "retry";
        store.setTokens(data.access_token, data.refresh_token);
        return "refreshed";
      } catch {
        return "retry";
      }
    })();

    refreshPromise = pending;
    try {
      return await pending;
    } finally {
      if (refreshPromise === pending) refreshPromise = null;
    }
  }

  /** 单个请求取消时结束等待，继续让其他请求共享正在执行的刷新。 */
  async function waitForRefresh(signal?: AbortSignal | null): Promise<RefreshResult> {
    if (!signal) return tryRefresh();
    signal.throwIfAborted();
    return new Promise<RefreshResult>((resolve, reject) => {
      const abort = () => reject(signal.reason);
      signal.addEventListener("abort", abort, { once: true });
      void tryRefresh()
        .then(resolve, reject)
        .finally(() => signal.removeEventListener("abort", abort));
    });
  }

  /** 统一注入当前会话的鉴权信息，每个请求最多重试一次 401。 */
  async function requestRaw(
    path: string,
    init: RequestInit = {},
    allowRetry = true
  ): Promise<Response> {
    init.signal?.throwIfAborted();
    const requestSessionVersion = sessionVersion;
    const headers = new Headers(init.headers);
    const token = store.getAccessToken();
    if (token && !headers.has("Authorization")) {
      headers.set("Authorization", `Bearer ${token}`);
    }
    const workspaceId = store.getWorkspaceId();
    if (workspaceId && !headers.has("X-Workspace-Id")) {
      headers.set("X-Workspace-Id", workspaceId);
    }

    const resp = await fetchFn(`${baseUrl}${path}`, {
      ...init,
      headers,
    });

    if (
      resp.status === 401 && allowRetry && path !== "/auth/token" &&
      requestSessionVersion === sessionVersion
    ) {
      const refreshToken = store.getRefreshToken();
      let result: RefreshResult;
      try {
        result = await waitForRefresh(init.signal);
        init.signal?.throwIfAborted();
      } catch (error) {
        void resp.body?.cancel().catch(() => undefined);
        throw error;
      }
      if (result === "refreshed" && requestSessionVersion === sessionVersion) {
        void resp.body?.cancel().catch(() => undefined);
        const retryHeaders = new Headers(init.headers);
        retryHeaders.delete("Authorization");
        return requestRaw(path, { ...init, headers: retryHeaders }, false);
      }
      if (
        result === "retry" && requestSessionVersion === sessionVersion &&
        store.getRefreshToken() === refreshToken
      ) {
        void resp.body?.cancel().catch(() => undefined);
        throw new ApiClientError("会话刷新暂时不可用", 503, "auth_refresh_unavailable");
      }
      if (
        result === "denied" && requestSessionVersion === sessionVersion &&
        store.getRefreshToken() === refreshToken
      ) {
        invalidatePendingRefresh();
        store.clear();
        if (options?.onAuthExpired) {
          options.onAuthExpired();
        } else if (
          typeof window !== "undefined" &&
          !window.location.pathname.startsWith("/login")
        ) {
          window.location.href = "/login";
        }
      }
    }

    if (!resp.ok) {
      let message = `请求失败 (${resp.status})`;
      let code = "http_error";
      try {
        const errBody = await resp.json();
        if (errBody?.error?.message) {
          message = errBody.error.message;
          code = errBody.error.code || code;
        } else if (typeof errBody?.detail === "string") {
          message = errBody.detail;
        }
      } catch {
        // 忽略非 JSON 错误体解析异常
      }
      init.signal?.throwIfAborted();
      throw new ApiClientError(message, resp.status, code);
    }

    return resp;
  }

  async function requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
    const resp = await requestRaw(path, init);
    return (await resp.json()) as T;
  }

  return {
    session: store,

    async login(email: string, password: string): Promise<UserProfile> {
      const form = new URLSearchParams();
      form.set("username", email.trim());
      form.set("password", password);
      const tokens = await requestJson<{
        access_token: string;
        refresh_token: string;
      }>("/auth/token", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: form.toString(),
      });
      invalidatePendingRefresh();
      store.setTokens(tokens.access_token, tokens.refresh_token);
      const me = await requestJson<UserProfile>("/auth/me");
      if (me.workspaces.length > 0 && !store.getWorkspaceId()) {
        store.setWorkspaceId(me.workspaces[0].id);
      }
      return me;
    },

    logout(): void {
      invalidatePendingRefresh();
      store.clear();
    },

    getMe(): Promise<UserProfile> {
      return requestJson<UserProfile>("/auth/me");
    },

    listAccounts(): Promise<EmailAccountItem[]> {
      return requestJson<EmailAccountItem[]>("/accounts");
    },

    /** 部分更新邮箱账号，别名和色标传 null 可清除原值。 */
    updateAccount(
      accountId: string,
      payload: {
        display_name?: string | null;
        color_tag?: AccountColorTag | null;
        ai_enabled?: boolean;
        is_default_sender?: boolean;
      }
    ): Promise<EmailAccountItem> {
      return requestJson<EmailAccountItem>(
        `/accounts/${encodeURIComponent(accountId)}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
    },

    bindImapAccount(payload: {
      email_address: string;
      auth_code: string;
      ai_enabled: boolean;
      sync_months: number;
    }): Promise<EmailAccountItem> {
      return requestJson<EmailAccountItem>("/accounts/imap", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },

    disconnectAccount(accountId: string): Promise<EmailAccountItem> {
      return requestJson<EmailAccountItem>(`/accounts/${accountId}/disconnect`, {
        method: "POST",
      });
    },

    listAccountFolders(accountId: string): Promise<MailFolderItem[]> {
      return requestJson<MailFolderItem[]>(`/accounts/${accountId}/folders`);
    },

    triggerSync(
      accountId: string,
      mode: "auto" | "initial" | "incremental" | "reconcile" = "auto"
    ): Promise<SyncRunItem> {
      return requestJson<SyncRunItem>(
        `/sync/accounts/${accountId}/trigger?mode=${mode}&background=true`,
        { method: "POST" }
      );
    },

    /** 触发当前工作区的全量账号同步，返回已启动任务和跳过原因。 */
    triggerAllSync(): Promise<{
      triggered: SyncRunItem[];
      skipped: { account_id: string; reason: string }[];
    }> {
      return requestJson("/sync/trigger-all", { method: "POST" });
    },

    /** 以当前会话订阅事件，取消或鉴权被拒绝时结束订阅。 */
    subscribeWorkspaceEvents(options: WorkspaceEventSubscriptionOptions): Promise<void> {
      return subscribeToWorkspaceEventStream(async (signal) => {
        try {
          return await requestRaw("/events/stream", {
            headers: { Accept: "text/event-stream" },
            signal,
          });
        } catch (error) {
          if (error instanceof ApiClientError && (error.status === 401 || error.status === 403)) {
            return null;
          }
          throw error;
        }
      }, options);
    },

    getSyncRun(runId: string): Promise<SyncRunItem> {
      return requestJson<SyncRunItem>(`/sync/runs/${runId}`);
    },

    /** 获取当前工作区的邮件统计，可随页面刷新一起取消。 */
    getMailStats(signal?: AbortSignal): Promise<MailStats> {
      return requestJson<MailStats>("/mail/stats", { signal });
    },

    /** 分页读取邮件列表，筛选条件变化时可取消旧请求。 */
    listMessages(params: {
      accountId?: string;
      isRead?: boolean;
      isStarred?: boolean;
      aiCategory?: string;
      aiStatus?: string;
      q?: string;
      onlyDeleted?: boolean;
      includeDeleted?: boolean;
      sender?: string;
      hasAttachment?: boolean;
      dateFrom?: string;
      dateTo?: string;
      searchScope?: MailSearchScope;
      sortBy?: MailSortBy;
      page?: number;
      pageSize?: number;
      signal?: AbortSignal;
    }): Promise<MailMessagePage> {
      const qs = new URLSearchParams();
      if (params.accountId) qs.set("account_id", params.accountId);
      if (params.isRead !== undefined) qs.set("is_read", String(params.isRead));
      if (params.isStarred !== undefined)
        qs.set("is_starred", String(params.isStarred));
      if (params.aiCategory) qs.set("ai_category", params.aiCategory);
      if (params.aiStatus) qs.set("ai_status", params.aiStatus);
      if (params.q && params.q.trim()) qs.set("q", params.q.trim());
      if (params.onlyDeleted !== undefined)
        qs.set("only_deleted", String(params.onlyDeleted));
      if (params.includeDeleted !== undefined)
        qs.set("include_deleted", String(params.includeDeleted));
      if (params.sender && params.sender.trim())
        qs.set("sender", params.sender.trim());
      if (params.hasAttachment !== undefined)
        qs.set("has_attachment", String(params.hasAttachment));
      if (params.dateFrom) qs.set("date_from", params.dateFrom);
      if (params.dateTo) qs.set("date_to", params.dateTo);
      if (params.searchScope && params.searchScope !== "all")
        qs.set("search_scope", params.searchScope);
      if (params.sortBy && params.sortBy !== "received_at_desc")
        qs.set("sort_by", params.sortBy);
      qs.set("page", String(params.page ?? 1));
      qs.set("page_size", String(params.pageSize ?? 20));
      return requestJson<MailMessagePage>(`/mail/messages?${qs.toString()}`, {
        signal: params.signal,
      });
    },

    batchMailAction(payload: {
      message_ids: string[];
      action: BatchMailAction;
    }): Promise<BatchMailActionResult> {
      return requestJson<BatchMailActionResult>("/mail/messages/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },

    /** 读取邮件详情，可在切换邮件或离开页面时取消。 */
    getMessageDetail(messageId: string, signal?: AbortSignal): Promise<MailMessageDetail> {
      return requestJson<MailMessageDetail>(`/mail/messages/${messageId}`, { signal });
    },

    updateMessageFlags(
      messageId: string,
      flags: { is_read?: boolean; is_starred?: boolean }
    ): Promise<MailMessageDetail> {
      return requestJson<MailMessageDetail>(`/mail/messages/${messageId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(flags),
      });
    },

    async downloadAttachment(
      messageId: string,
      attachmentId: string,
      fallbackFilename: string
    ): Promise<void> {
      const resp = await requestRaw(
        `/mail/messages/${messageId}/attachments/${attachmentId}/download`
      );
      const blob = await resp.blob();
      const filename = parseFilenameFromDisposition(
        resp.headers.get("Content-Disposition"),
        fallbackFilename
      );
      const url = window.URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.URL.revokeObjectURL(url);
    },

    listAIRules(): Promise<AIFilterRuleItem[]> {
      return requestJson<AIFilterRuleItem[]>("/ai/rules");
    },

    createAIRule(payload: {
      rule_type: AIRuleType;
      pattern: string;
      description?: string;
      is_enabled?: boolean;
    }): Promise<AIFilterRuleItem> {
      return requestJson<AIFilterRuleItem>("/ai/rules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },

    updateAIRule(
      ruleId: string,
      payload: {
        rule_type?: AIRuleType;
        pattern?: string;
        description?: string;
        is_enabled?: boolean;
      }
    ): Promise<AIFilterRuleItem> {
      return requestJson<AIFilterRuleItem>(`/ai/rules/${ruleId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },

    async deleteAIRule(ruleId: string): Promise<void> {
      await requestRaw(`/ai/rules/${ruleId}`, { method: "DELETE" });
    },

    importDefaultAIRules(): Promise<{
      created_count: number;
      total_rules: number;
    }> {
      return requestJson<{ created_count: number; total_rules: number }>(
        "/ai/rules/import-defaults",
        { method: "POST" }
      );
    },

    reanalyzeMessage(messageId: string): Promise<AIAnalysisItem> {
      return requestJson<AIAnalysisItem>(`/ai/messages/${messageId}/analyze`, {
        method: "POST",
      });
    },

    analyzePendingMessages(options?: {
      includeFailed?: boolean;
      limit?: number;
      background?: boolean;
    }): Promise<{ queued_count: number; background: boolean }> {
      const qs = new URLSearchParams();
      if (options?.includeFailed !== undefined) {
        qs.set("include_failed", String(options.includeFailed));
      }
      if (options?.limit !== undefined) {
        qs.set("limit", String(options.limit));
      }
      if (options?.background !== undefined) {
        qs.set("background", String(options.background));
      }
      const query = qs.toString();
      return requestJson<{ queued_count: number; background: boolean }>(
        `/ai/analyze-pending${query ? `?${query}` : ""}`,
        { method: "POST" }
      );
    },

    draftReply(
      messageId: string,
      instruction?: string
    ): Promise<ReplyDraftResult> {
      return requestJson<ReplyDraftResult>(
        `/ai/messages/${messageId}/draft-reply`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            instruction: instruction?.trim() || undefined,
          }),
        }
      );
    },

    createSendMailApproval(payload: {
      idempotency_key: string;
      account_id: string;
      reply_to_message_id?: string | null;
      to_recipients: string[];
      cc_recipients: string[];
      subject: string;
      body_text: string;
    }): Promise<ApprovalItem> {
      return requestJson<ApprovalItem>("/approvals/send-mail", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },

    createDeleteMailApproval(payload: {
      idempotency_key: string;
      message_ids: string[];
      sync_remote_trash?: boolean;
    }): Promise<ApprovalItem> {
      return requestJson<ApprovalItem>("/approvals/delete-mail", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          idempotency_key: payload.idempotency_key,
          message_ids: payload.message_ids,
          sync_remote_trash: Boolean(payload.sync_remote_trash),
        }),
      });
    },

    listApprovals(statusFilter?: string, limit = 50): Promise<ApprovalItem[]> {
      const qs = new URLSearchParams();
      if (statusFilter && statusFilter.trim()) {
        qs.set("status", statusFilter.trim());
      }
      qs.set("limit", String(limit));
      return requestJson<ApprovalItem[]>(`/approvals?${qs.toString()}`);
    },

    getApproval(approvalId: string): Promise<ApprovalItem> {
      return requestJson<ApprovalItem>(`/approvals/${approvalId}`);
    },

    approveApproval(approvalId: string): Promise<ApprovalItem> {
      return requestJson<ApprovalItem>(`/approvals/${approvalId}/approve`, {
        method: "POST",
      });
    },

    rejectApproval(approvalId: string): Promise<ApprovalItem> {
      return requestJson<ApprovalItem>(`/approvals/${approvalId}/reject`, {
        method: "POST",
      });
    },

    reconcileApproval(
      approvalId: string,
      payload: {
        resolution: ReconcileResolution;
        note?: string | null;
      }
    ): Promise<ApprovalItem> {
      return requestJson<ApprovalItem>(`/approvals/${approvalId}/reconcile`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          resolution: payload.resolution,
          note: payload.note?.trim() || undefined,
        }),
      });
    },
  };
}

export const apiClient = createApiClient();
