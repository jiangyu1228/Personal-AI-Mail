export interface SessionStore {
  getAccessToken(): string | null;
  getRefreshToken(): string | null;
  getWorkspaceId(): string | null;
  setTokens(accessToken: string, refreshToken: string): void;
  setWorkspaceId(workspaceId: string): void;
  clear(): void;
}

interface SessionTokens {
  accessToken: string | null;
  refreshToken: string | null;
}

export interface SessionSnapshot extends SessionTokens {
  workspaceId: string | null;
  sessionId: string | null;
}

export const EMPTY_SESSION: SessionSnapshot = {
  accessToken: null, refreshToken: null, workspaceId: null, sessionId: null,
};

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

const LEGACY_SESSION_ID = "legacy";

export class BrowserSessionStore implements SessionStore {
  private readonly activeKey = "mailos_active_session";
  private readonly accessKey = "mailos_access_token";
  private readonly refreshKey = "mailos_refresh_token";
  private readonly workspaceKey = "mailos_workspace_id";

  private sessionKey(id: string): string {
    return `mailos_session:${id}`;
  }

  private tokensKey(id: string): string {
    return `mailos_tokens:${id}`;
  }

  private workspaceSelectionKey(id: string): string {
    return `mailos_workspace:${id}`;
  }

  /** 从指定登录会话读取令牌，以兼容升级前保存的单独令牌。 */
  private readTokens(storage: Storage, id: string): SessionTokens | null {
    const saved = storage.getItem(this.tokensKey(id));
    if (!saved) return null;
    try {
      return JSON.parse(saved) as SessionTokens;
    } catch {
      return null;
    }
  }

  /** 一次固定会话 ID，再读取该会话的令牌和工作区。 */
  snapshot(): SessionSnapshot {
    if (typeof window === "undefined") return EMPTY_SESSION;
    const storage = window.localStorage;
    const sessionId = storage.getItem(this.activeKey);
    if (sessionId) {
      const initialWorkspace = storage.getItem(this.sessionKey(sessionId));
      const tokens = this.readTokens(storage, sessionId);
      if (initialWorkspace === null || tokens === null) return EMPTY_SESSION;
      return {
        ...tokens,
        sessionId,
        workspaceId: storage.getItem(this.workspaceSelectionKey(sessionId)) ?? (initialWorkspace || null),
      };
    }
    const legacyTokens = {
      accessToken: storage.getItem(this.accessKey),
      refreshToken: storage.getItem(this.refreshKey),
    };
    const workspaceId = storage.getItem(this.workspaceSelectionKey(LEGACY_SESSION_ID))
      ?? storage.getItem(this.workspaceKey);
    if (!legacyTokens.accessToken && !legacyTokens.refreshToken) {
      return { ...EMPTY_SESSION, workspaceId };
    }
    return {
      ...(this.readTokens(storage, LEGACY_SESSION_ID) ?? legacyTokens),
      workspaceId,
      sessionId: LEGACY_SESSION_ID,
    };
  }

  /** 先准备完整的新会话，再发布活动 ID；旧标签页只能写入原会话的键。 */
  startSession(
    accessToken: string, refreshToken: string, workspaceId: string | null, previousId: string | null
  ): SessionSnapshot {
    const storage = window.localStorage;
    const sessionId = window.crypto.getRandomValues(new Uint32Array(4)).join("-");
    this.writeTokens(storage, sessionId, accessToken, refreshToken);
    storage.setItem(this.sessionKey(sessionId), workspaceId ?? "");
    if (this.snapshot().sessionId !== previousId) {
      this.endSession(sessionId);
      throw new DOMException("登录会话已切换，请重试", "AbortError");
    }
    storage.setItem(this.activeKey, sessionId);
    if (previousId) this.endSession(previousId);
    return { accessToken, refreshToken, workspaceId, sessionId };
  }

  private writeTokens(
    storage: Storage, sessionId: string, accessToken: string, refreshToken: string
  ): void {
    storage.setItem(this.tokensKey(sessionId), JSON.stringify({ accessToken, refreshToken }));
  }

  /** 刷新只写入发起刷新时的登录 ID，无法修改其他账号的令牌或工作区。 */
  rotateTokens(sessionId: string, accessToken: string, refreshToken: string): void {
    const storage = window.localStorage;
    this.writeTokens(storage, sessionId, accessToken, refreshToken);
    if (this.snapshot().sessionId !== sessionId) storage.removeItem(this.tokensKey(sessionId));
  }

  /** 仅更新指定登录会话的工作区，避免覆盖同时刷新得到的令牌。 */
  selectWorkspace(sessionId: string, workspaceId: string): void {
    window.localStorage.setItem(this.workspaceSelectionKey(sessionId), workspaceId);
  }

  /** 注销时移除指定会话的存在标记；迟到令牌无法重新激活它。 */
  endSession(sessionId: string): void {
    const storage = window.localStorage;
    if (sessionId === LEGACY_SESSION_ID) {
      storage.removeItem(this.accessKey);
      storage.removeItem(this.refreshKey);
      storage.removeItem(this.workspaceKey);
    } else {
      storage.removeItem(this.sessionKey(sessionId));
    }
    storage.removeItem(this.tokensKey(sessionId));
    storage.removeItem(this.workspaceSelectionKey(sessionId));
  }

  getAccessToken(): string | null {
    return this.snapshot().accessToken;
  }
  getRefreshToken(): string | null {
    return this.snapshot().refreshToken;
  }
  getWorkspaceId(): string | null {
    return this.snapshot().workspaceId;
  }
  setTokens(accessToken: string, refreshToken: string): void {
    if (typeof window === "undefined") return;
    const { sessionId, workspaceId } = this.snapshot();
    if (sessionId) this.rotateTokens(sessionId, accessToken, refreshToken);
    else this.startSession(accessToken, refreshToken, workspaceId, null);
  }
  setWorkspaceId(workspaceId: string): void {
    if (typeof window === "undefined") return;
    this.selectWorkspace(this.snapshot().sessionId ?? LEGACY_SESSION_ID, workspaceId);
  }
  clear(): void {
    if (typeof window === "undefined") return;
    this.endSession(this.snapshot().sessionId ?? LEGACY_SESSION_ID);
  }
}
