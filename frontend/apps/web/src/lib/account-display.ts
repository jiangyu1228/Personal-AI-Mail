import type { EmailAccountItem } from "./api-client.ts";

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

/** 查询可由 Tailwind 扫描的徽章样式，缺失或不识别的色标用石板灰。 */
export function getAccountColorClasses(tag?: AccountColorTag | null): string {
  return tag && Object.hasOwn(ACCOUNT_COLOR_CLASSES, tag)
    ? ACCOUNT_COLOR_CLASSES[tag]
    : ACCOUNT_COLOR_CLASSES.slate;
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
