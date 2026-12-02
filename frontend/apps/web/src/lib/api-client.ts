import type { AccountColorTag } from "./account-display.ts";
import { parseFilenameFromDisposition } from "./format.ts";
import { subscribeToWorkspaceEventStream } from "./workspace-events.ts";
import type { WorkspaceEventSubscriptionOptions } from "./workspace-events.ts";

import { BrowserSessionStore, EMPTY_SESSION, type SessionSnapshot, type SessionStore } from "./session-store.ts";

export type { AccountColorTag } from "./account-display.ts";
export type { WorkspaceEvent } from "./workspace-events.ts";
export { BrowserSessionStore, MemorySessionStore, type SessionStore } from "./session-store.ts";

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

export type ImapAccountProvider = "imap_qq" | "imap_gmail";

export interface AccountCapabilities {
  gmail_oauth_enabled: boolean;
}

export interface GmailOAuthAuthorizeResult {
  authorize_url: string;
  launch_ticket: string;
  state_expires_in: number;
}

export interface EmailAccountItem {
  id: string;
  workspace_id: string;
  provider: string;
  email_address: string;
  auth_type: string;
  connection_status: "connected" | "disconnected" | "reauth_required" | string;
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
export type MailSearchMode = "keyword" | "semantic";
export type MailSortBy = "received_at_desc" | "received_at_asc" | "relevance";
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
  match_excerpt?: {
    source: "subject" | "sender" | "body" | "ai";
    text: string;
    matched_term?: string | null;
  } | null;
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
  gmail_ids?: string[];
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
  gmail_trash_in_flight?: { account_id: string; gmail_id: string } | null;
  gmail_trash_rejected?: { account_id: string; gmail_id: string; error_code: string };
  gmail_receipt_after_resolution?: boolean;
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

type RefreshResult = "refreshed" | "denied" | "retry" | "superseded";

interface RequestScope {
  version: number;
  key: string;
}

interface IdentityScope {
  version: number;
  sessionId: string | null;
}

interface TokenPair {
  access_token: string;
  refresh_token: string;
}

/** 标识工作区与登录会话，例行刷新令牌时保持稳定。 */
function sessionScope(snapshot: SessionSnapshot): string {
  return JSON.stringify([
    snapshot.sessionId ?? Boolean(snapshot.refreshToken || snapshot.accessToken),
    snapshot.workspaceId,
  ]);
}

/** 创建统一后端 API 客户端，按当前会话注入 JWT 并支持 401 自动刷新。 */
export function createApiClient(options?: {
  baseUrl?: string;
  sessionStore?: SessionStore;
  fetchImpl?: typeof fetch;
  onAuthExpired?: () => void;
  onWorkspaceChanged?: () => void;
}) {
  const baseUrl = (
    options?.baseUrl ||
    process.env.NEXT_PUBLIC_API_BASE_URL ||
    "http://localhost:8000"
  ).replace(/\/+$/, "");
  const store = options?.sessionStore ?? new BrowserSessionStore();
  const browserStore = typeof window !== "undefined" && store instanceof BrowserSessionStore
    ? store : null;
  const fetchFn = options?.fetchImpl ?? fetch;
  let sessionVersion = 0;
  let identityVersion = 0;
  let browserScope: string | undefined;
  let scopeController = new AbortController();
  let refreshPromise: Promise<RefreshResult> | null = null;

  /** 读取同一会话快照，兼容现有的自定义会话存储。 */
  function snapshot(): SessionSnapshot {
    return browserStore?.snapshot() ?? {
      accessToken: store.getAccessToken(),
      refreshToken: store.getRefreshToken(),
      workspaceId: store.getWorkspaceId(),
      sessionId: null,
    };
  }

  /** 页面绑定到启动时的会话，直到同页登录成功或重新加载。 */
  function captureScope(): RequestScope {
    const key = sessionScope(snapshot());
    if (browserStore) browserScope ??= key;
    return { version: sessionVersion, key: browserScope ?? key };
  }

  /** 令牌更新不改变请求所属的工作区和登录身份。 */
  function isScopeCurrent(scope: RequestScope, current = snapshot()): boolean {
    return scope.version === sessionVersion && scope.key === sessionScope(current);
  }

  /** 在发送和消费响应前确认工作区和登录身份仍然有效。 */
  function requireScope(scope: RequestScope): SessionSnapshot {
    const current = snapshot();
    if (!isScopeCurrent(scope, current)) {
      throw new DOMException("登录会话或工作区已切换", "AbortError");
    }
    return current;
  }

  /** 会话结束或切换工作区时，终止旧事件流并忽略迟到的刷新结果。 */
  function invalidateScope(): void {
    sessionVersion += 1;
    refreshPromise = null;
    scopeController.abort();
    scopeController = new AbortController();
  }

  /** 身份改变时终止旧请求，只有成功登录才把本页绑定到新的会话。 */
  function invalidateIdentity(): void {
    identityVersion += 1;
    invalidateScope();
  }

  /** 注销只影响原会话，其他标签页新建立的会话继续有效。 */
  function endSession(sessionId: string | null): void {
    if (browserStore) {
      if (sessionId) browserStore.endSession(sessionId);
    } else {
      store.clear();
    }
    invalidateIdentity();
  }

  /** 只有刷新令牌明确被拒绝时才结束会话，临时故障允许后续请求重试。 */
  async function tryRefresh(scope: RequestScope): Promise<RefreshResult> {
    if (refreshPromise) return refreshPromise;
    const { refreshToken, sessionId } = requireScope(scope);
    if (!refreshToken) return "denied";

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
        const data = (await resp.json()) as TokenPair;
        const current = snapshot();
        if (!isScopeCurrent(scope, current) || current.refreshToken !== refreshToken) return "superseded";
        if (!data.access_token || !data.refresh_token) return "retry";
        if (browserStore && sessionId) {
          browserStore.rotateTokens(sessionId, data.access_token, data.refresh_token);
        } else {
          store.setTokens(data.access_token, data.refresh_token);
        }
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
  async function waitForRefresh(scope: RequestScope, signal?: AbortSignal | null): Promise<RefreshResult> {
    if (!signal) return tryRefresh(scope);
    signal.throwIfAborted();
    return new Promise<RefreshResult>((resolve, reject) => {
      const abort = () => reject(signal.reason);
      signal.addEventListener("abort", abort, { once: true });
      void tryRefresh(scope)
        .then(resolve, reject)
        .finally(() => signal.removeEventListener("abort", abort));
    });
  }

  /** 统一注入当前会话的鉴权信息，每个请求最多重试一次 401。 */
  async function requestRaw(
    path: string,
    init: RequestInit = {},
    scope: RequestScope | null = captureScope(),
    allowRetry = true
  ): Promise<Response> {
    init.signal?.throwIfAborted();
    const { accessToken, workspaceId } = scope ? requireScope(scope) : EMPTY_SESSION;
    const headers = new Headers(init.headers);
    if (accessToken && !headers.has("Authorization")) {
      headers.set("Authorization", `Bearer ${accessToken}`);
    }
    if (workspaceId && !headers.has("X-Workspace-Id")) {
      headers.set("X-Workspace-Id", workspaceId);
    }

    const resp = await fetchFn(`${baseUrl}${path}`, {
      ...init,
      headers,
    });

    let current: SessionSnapshot;
    try {
      init.signal?.throwIfAborted();
      current = scope ? requireScope(scope) : EMPTY_SESSION;
    } catch (error) {
      void resp.body?.cancel().catch(() => undefined);
      throw error;
    }

    let sessionExpired = false;
    if (resp.status === 401 && allowRetry && scope) {
      let result: RefreshResult;
      const refreshToken = current.refreshToken;
      try {
        result = current.accessToken && current.accessToken !== accessToken
          ? "refreshed" : await waitForRefresh(scope, init.signal);
        init.signal?.throwIfAborted();
        current = requireScope(scope);
      } catch (error) {
        void resp.body?.cancel().catch(() => undefined);
        throw error;
      }
      if (result === "refreshed" || (current.accessToken && current.accessToken !== accessToken)) {
        void resp.body?.cancel().catch(() => undefined);
        const retryHeaders = new Headers(init.headers);
        retryHeaders.delete("Authorization");
        return requestRaw(path, { ...init, headers: retryHeaders }, scope, false);
      }
      if (
        result === "retry" &&
        current.refreshToken === refreshToken
      ) {
        void resp.body?.cancel().catch(() => undefined);
        throw new ApiClientError("会话刷新暂时不可用", 503, "auth_refresh_unavailable");
      }
      if (
        result === "denied" &&
        current.refreshToken === refreshToken
      ) {
        endSession(current.sessionId);
        sessionExpired = true;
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
      if (!sessionExpired && scope) requireScope(scope);
      throw new ApiClientError(message, resp.status, code);
    }

    return resp;
  }

  async function requestJson<T>(
    path: string, init: RequestInit = {}, scope: RequestScope | null = captureScope()
  ): Promise<T> {
    const resp = await requestRaw(path, init, scope);
    const data = (await resp.json()) as T;
    init.signal?.throwIfAborted();
    if (scope) requireScope(scope);
    return data;
  }

  /** 登录和注册不受原工作区选择影响，换了登录身份时才丢弃迟到的自动登录。 */
  function captureIdentity(): IdentityScope {
    return { version: identityVersion, sessionId: snapshot().sessionId };
  }

  /** 用新令牌查询成员工作区，确认后启用新会话。 */
  async function startSession(tokens: TokenPair, identity: IdentityScope): Promise<UserProfile> {
    const me = await requestJson<UserProfile>("/auth/me", {
      headers: { Authorization: `Bearer ${tokens.access_token}` },
    }, null);
    const current = snapshot();
    if (identity.version !== identityVersion || identity.sessionId !== current.sessionId) {
      throw new DOMException("登录会话已切换，请重试", "AbortError");
    }
    const workspaceId = me.workspaces.find((workspace) => workspace.id === current.workspaceId)?.id
      ?? me.workspaces[0]?.id ?? null;
    if (browserStore) {
      const session = browserStore.startSession(
        tokens.access_token, tokens.refresh_token, workspaceId, current.sessionId
      );
      browserScope = sessionScope(session);
    } else {
      store.clear();
      store.setTokens(tokens.access_token, tokens.refresh_token);
      if (workspaceId) store.setWorkspaceId(workspaceId);
    }
    invalidateIdentity();
    return me;
  }

  return {
    session: store,

    /** 其他标签页切换会话时重新加载本页，丢弃旧页面里的邮件和草稿。 */
    watchBrowserSession(): () => void {
      if (!browserStore) return () => {};
      const scope = captureScope();
      let reloading = false;
      function reloadIfChanged() {
        const currentScope = sessionScope(snapshot());
        if (reloading || browserScope === currentScope) return;
        if (window.location.pathname === "/login") {
          browserScope = currentScope;
          invalidateScope();
          return;
        }
        reloading = true;
        invalidateScope();
        window.location.reload();
      }
      window.addEventListener("storage", reloadIfChanged);
      window.addEventListener("pageshow", reloadIfChanged);
      if (!isScopeCurrent(scope)) reloadIfChanged();
      return () => {
        window.removeEventListener("storage", reloadIfChanged);
        window.removeEventListener("pageshow", reloadIfChanged);
      };
    },

    /** 读取登录页可用的公开操作。 */
    getAuthCapabilities(signal?: AbortSignal): Promise<{ self_register_enabled: boolean }> {
      return requestJson("/auth/capabilities", { signal, cache: "no-store" }, null);
    },

    /** 密码登录成功后载入工作区，再启用新会话。 */
    async login(email: string, password: string): Promise<UserProfile> {
      const identity = captureIdentity();
      const form = new URLSearchParams();
      form.set("username", email.trim());
      form.set("password", password);
      const tokens = await requestJson<TokenPair>("/auth/token", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: form.toString(),
      }, null);
      return startSession(tokens, identity);
    },

    /** 注册新用户，载入其专属工作区并登录。 */
    async register(email: string, password: string): Promise<UserProfile> {
      const identity = captureIdentity();
      const response = await requestRaw("/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim(), password }),
      }, null);
      try {
        const tokens = (await response.json()) as TokenPair;
        return await startSession(tokens, identity);
      } catch {
        throw new ApiClientError("账号已创建，请使用新账号登录", 201, "registration_login_required");
      }
    },

    /** 使用当前身份提交改密请求，并在服务端返回新令牌对时安全轮换当前会话令牌。 */
    async changePassword(oldPassword: string, newPassword: string): Promise<void> {
      const scope = captureScope();
      const resp = await requestRaw("/auth/change-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
      }, scope);
      if (resp.status === 204) return;
      let data: Partial<TokenPair> | null = null;
      try {
        data = (await resp.json()) as Partial<TokenPair>;
      } catch {
        return;
      }
      const current = requireScope(scope);
      if (data?.access_token && data?.refresh_token) {
        if (browserStore && current.sessionId) {
          browserStore.rotateTokens(current.sessionId, data.access_token, data.refresh_token);
        } else {
          store.setTokens(data.access_token, data.refresh_token);
        }
      }
    },

    /** 服务端确认成员权限后再持久化选择，拒绝时保留当前工作区。 */
    async selectWorkspace(workspaceId: string): Promise<void> {
      const scope = captureScope();
      if (requireScope(scope).workspaceId === workspaceId) return;
      const workspace = await requestJson<WorkspaceInfo>("/auth/workspace", {
        headers: { "X-Workspace-Id": workspaceId },
        cache: "no-store",
      }, scope);
      const current = requireScope(scope);
      if (workspace.id !== workspaceId) {
        throw new ApiClientError("工作区校验失败", 403, "workspace_access_denied");
      }
      if (browserStore && current.sessionId) {
        browserStore.selectWorkspace(current.sessionId, workspaceId);
      } else {
        store.setWorkspaceId(workspaceId);
      }
      invalidateScope();
      options?.onWorkspaceChanged?.();
    },

    logout(): void {
      const scope = captureScope();
      const current = snapshot();
      if (isScopeCurrent(scope, current)) endSession(current.sessionId);
    },

    /** 对工作区绑定的延迟回调和订阅提供统一的失效信号。 */
    workspaceActivity() {
      const scope = captureScope();
      return { signal: scopeController.signal, isCurrent: () => isScopeCurrent(scope) };
    },

    getMe(signal?: AbortSignal): Promise<UserProfile> {
      return requestJson<UserProfile>("/auth/me", { signal });
    },

    listAccounts(): Promise<EmailAccountItem[]> {
      return requestJson<EmailAccountItem[]>("/accounts");
    },

    getAccountCapabilities(): Promise<AccountCapabilities> {
      return requestJson<AccountCapabilities>("/accounts/capabilities");
    },

    getGmailOAuthAuthorizeUrl(browserProof: string, params?: {
      ai_enabled?: boolean;
      sync_months?: number;
      account_id?: string;
    }): Promise<GmailOAuthAuthorizeResult> {
      const qs = new URLSearchParams();
      if (params?.ai_enabled !== undefined) {
        qs.set("ai_enabled", String(params.ai_enabled));
      }
      if (params?.sync_months !== undefined) {
        qs.set("sync_months", String(params.sync_months));
      }
      if (params?.account_id) {
        qs.set("account_id", params.account_id);
      }
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      return requestJson<GmailOAuthAuthorizeResult>(
        `/accounts/gmail/oauth/authorize${suffix}`,
        { headers: { "X-OAuth-Browser-Proof": browserProof } }
      );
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
      provider?: ImapAccountProvider;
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
    async subscribeWorkspaceEvents(options: WorkspaceEventSubscriptionOptions): Promise<void> {
      const scope = captureScope();
      const controller = new AbortController();
      const sources = [options.signal, scopeController.signal];
      if (sources.some((signal) => signal.aborted)) return;
      const stop = () => controller.abort();
      for (const signal of sources) signal.addEventListener("abort", stop, { once: true });
      try {
        await subscribeToWorkspaceEventStream(async (signal) => {
          if (!isScopeCurrent(scope)) return null;
          try {
            return await requestRaw("/events/stream", {
              headers: { Accept: "text/event-stream" },
              signal,
            }, scope);
          } catch (error) {
            if (error instanceof ApiClientError && (error.status === 401 || error.status === 403)) {
              return null;
            }
            throw error;
          }
        }, {
          signal: controller.signal,
          onOpen: () => {
            if (isScopeCurrent(scope)) options.onOpen?.();
          },
          onEvent: (event) => {
            if (isScopeCurrent(scope)) options.onEvent(event);
          },
        });
      } finally {
        for (const signal of sources) signal.removeEventListener("abort", stop);
      }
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
      searchMode?: MailSearchMode;
      sortBy?: MailSortBy;
      page?: number;
      pageSize?: number;
      signal?: AbortSignal;
    }): Promise<MailMessagePage> {
      const qs = new URLSearchParams();
      const query = params.q?.trim();
      const semantic = Boolean(query) && params.searchMode === "semantic";
      if (params.accountId) qs.set("account_id", params.accountId);
      if (params.isRead !== undefined) qs.set("is_read", String(params.isRead));
      if (params.isStarred !== undefined)
        qs.set("is_starred", String(params.isStarred));
      if (params.aiCategory) qs.set("ai_category", params.aiCategory);
      if (params.aiStatus) qs.set("ai_status", params.aiStatus);
      if (query) qs.set("q", query);
      if (semantic) qs.set("search_mode", "semantic");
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
      if (params.sortBy === "received_at_asc" || (semantic && params.sortBy))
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
      const scope = captureScope();
      const path = `/mail/messages/${messageId}/attachments/${attachmentId}/download`;
      const resp = await requestRaw(path, {}, scope);
      const blob = await resp.blob();
      requireScope(scope);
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

    /** 在当前工作区拟定候选稿，编辑器采用后才进入原有的人工审批流程。 */
    composeDraft(payload: {
      account_id: string;
      instruction: string;
      language?: "zh-CN" | "en-US";
      reply_to_message_id?: string | null;
      draft?: { subject: string; body_text: string };
    }, signal?: AbortSignal): Promise<ReplyDraftResult> {
      return requestJson<ReplyDraftResult>("/ai/drafts/compose", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal,
      });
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
        expected_updated_at?: string;
      }
    ): Promise<ApprovalItem> {
      return requestJson<ApprovalItem>(`/approvals/${approvalId}/reconcile`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          resolution: payload.resolution,
          note: payload.note?.trim() || undefined,
          expected_updated_at: payload.expected_updated_at,
        }),
      });
    },
  };
}

export const apiClient = createApiClient({
  onWorkspaceChanged: () => window.location.reload(),
});
