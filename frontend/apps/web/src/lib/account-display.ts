import type { EmailAccountItem, ImapAccountProvider } from "./api-client.ts";

export const ACCOUNT_COLOR_TAGS = [
  "blue",
  "violet",
  "emerald",
  "amber",
  "rose",
  "slate",
] as const;

export type AccountColorTag = (typeof ACCOUNT_COLOR_TAGS)[number];

export const ACCOUNT_COLOR_LABELS: Readonly<Record<AccountColorTag, string>> = {
  blue: "蓝色",
  violet: "紫色",
  emerald: "翠绿色",
  amber: "琥珀色",
  rose: "玫瑰色",
  slate: "石板灰",
};

const ACCOUNT_COLOR_CLASSES: Record<AccountColorTag, string> = {
  blue: "bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-200",
  violet: "bg-violet-100 text-violet-800 dark:bg-violet-950 dark:text-violet-200",
  emerald: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200",
  amber: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  rose: "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-200",
  slate: "bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200",
};

export interface ImapProviderGuideConfig {
  provider: ImapAccountProvider;
  label: string;
  shortLabel: string;
  cardTitle: string;
  emailLabel: string;
  emailPlaceholder: string;
  secretLabel: string;
  secretPlaceholder: string;
  connectingHost: string;
  guideTitle: string;
  guideSteps: readonly string[];
}

export const IMAP_PROVIDER_CONFIGS: Readonly<Record<ImapAccountProvider, ImapProviderGuideConfig>> = {
  imap_qq: {
    provider: "imap_qq",
    label: "QQ 邮箱",
    shortLabel: "QQ",
    cardTitle: "绑定 / 更新 QQ 邮箱",
    emailLabel: "QQ 邮箱地址",
    emailPlaceholder: "your_number@qq.com",
    secretLabel: "16 位 IMAP/SMTP 授权码",
    secretPlaceholder: "xxxx xxxx xxxx xxxx",
    connectingHost: "imap.qq.com",
    guideTitle: "QQ 邮箱接入前必读：",
    guideSteps: [
      "前往 QQ 邮箱网页版「设置 → 账户」，开启 IMAP/SMTP 服务并生成 16 位授权码（非 QQ 登录密码）。",
      "在同一页面检查「收取选项」，将客户端收取邮件范围改为「全部」（否则服务器默认只返回最近 30 天邮件）。",
    ],
  },
  imap_gmail: {
    provider: "imap_gmail",
    label: "Gmail",
    shortLabel: "Gmail",
    cardTitle: "绑定 / 更新 Gmail（应用专用密码）",
    emailLabel: "Gmail 邮箱地址",
    emailPlaceholder: "your_name@gmail.com",
    secretLabel: "16 位 Google 应用专用密码",
    secretPlaceholder: "xxxx xxxx xxxx xxxx（粘贴时自动去空格）",
    connectingHost: "imap.gmail.com",
    guideTitle: "Gmail 接入前必读：",
    guideSteps: [
      "在 Google 账号「安全性」中先开启「两步验证 (2FA)」，再进入「应用专用密码」生成 16 位密码（非 Google 登录密码）。",
      "确认 Gmail 网页端「设置 → 转发和 POP/IMAP」已允许 IMAP 访问，且后端运行网络可直连 imap.gmail.com:993 与 smtp.gmail.com:465。",
      "首次绑定仅默认同步 INBOX，自动跳过 [Gmail]/All Mail、垃圾邮件与已删除邮件，避免同一封邮件重复入库与重复消耗 AI 额度。",
    ],
  },
};

/** 返回服务商完整展示名称，兼容历史及未知标识。 */
export function getProviderLabel(provider?: string | null): string {
  if (!provider) return "邮箱";
  if (provider === "imap_qq" || provider === "qq") return "QQ 邮箱";
  if (provider === "imap_gmail") return "Gmail";
  if (provider === "gmail_oauth") return "Gmail (OAuth)";
  if (provider.toLowerCase().includes("gmail")) return "Gmail";
  return provider;
}

/** 返回侧边栏与紧凑标签使用的服务商短名称。 */
export function getProviderShortLabel(provider?: string | null): string {
  if (!provider) return "邮箱";
  if (provider === "imap_qq" || provider === "qq") return "QQ";
  if (provider.toLowerCase().includes("gmail")) return "Gmail";
  return provider;
}

/** 返回服务商徽章配色，保持与 Tailwind 静态类名扫描兼容。 */
export function getProviderBadgeClasses(provider?: string | null): string {
  if (provider === "imap_qq" || provider === "qq") {
    return "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-200";
  }
  if (provider && provider.toLowerCase().includes("gmail")) {
    return "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-200";
  }
  return ACCOUNT_COLOR_CLASSES.slate;
}

/** 查询可由 Tailwind 扫描的徽章样式，缺失或不识别的色标用石板灰。 */
export function getAccountColorClasses(tag?: AccountColorTag | null): string {
  return tag && Object.hasOwn(ACCOUNT_COLOR_CLASSES, tag)
    ? ACCOUNT_COLOR_CLASSES[tag]
    : ACCOUNT_COLOR_CLASSES.slate;
}

/** 将 Google OAuth 回调重定向查询参数映射为用户可读提示（URL 不含任何敏感信息）。 */
export function formatOAuthCallbackFeedback(
  oauthStatus: string | null,
  reason?: string | null
): { type: "ok" | "err"; text: string } | null {
  if (oauthStatus === "success") {
    return {
      type: "ok",
      text: "Google OAuth 授权成功，已安全加密保存令牌并连接 Gmail 账号。",
    };
  }
  if (oauthStatus !== "error") {
    return null;
  }
  const reasonMap: Record<string, string> = {
    access_denied: "已取消 Google OAuth 授权。",
    invalid_state: "授权会话已过期或无效，请重新发起 Google OAuth 授权。",
    account_provider_mismatch:
      "该 Gmail 地址已通过其他方式（如应用专用密码）绑定，请沿用原方式连接。",
    oauth_account_mismatch: "选择的 Google 邮箱与待重新授权的账号不同，请选择原邮箱。",
    oauth_target_unavailable: "待重新授权的账号已不可用，请刷新账号列表后重试。",
    oauth_target_changed: "账号连接已变更，请从账号列表重新发起授权。",
    workspace_forbidden: "当前用户已无权访问发起授权时的工作区，已中止绑定。",
    oauth_connection_failed:
      "连接 Google OAuth 服务超时，请检查后端网络或 OUTBOUND_HTTP_PROXY 代理配置。",
    oauth_invalid_grant: "Google 授权码已过期，请重新点击授权按钮。",
    state_store_unavailable: "后端 Redis 状态存储暂不可用，请稍后重试。",
  };
  return {
    type: "err",
    text:
      (reason && reasonMap[reason]) ||
      `Google OAuth 授权未完成（${reason || "未知错误"}），请重试。`,
  };
}

/** 在已连接账号中依次选择指定账号、默认发件账号或首个可用账号。 */
export function pickSenderAccount(
  accounts: EmailAccountItem[],
  preferredAccountId?: string
): string {
  const connected = accounts.filter(
    (account) => account.connection_status === "connected"
  );
  return (
    connected.find((account) => account.id === preferredAccountId)?.id ??
    connected.find((account) => account.is_default_sender)?.id ??
    connected[0]?.id ??
    ""
  );
}
