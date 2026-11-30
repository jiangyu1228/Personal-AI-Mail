import assert from "node:assert/strict";
import test from "node:test";

import {
  ACCOUNT_COLOR_LABELS,
  ACCOUNT_COLOR_TAGS,
  IMAP_PROVIDER_CONFIGS,
  formatOAuthCallbackFeedback,
  getAccountColorClasses,
  getProviderBadgeClasses,
  getProviderLabel,
  getProviderShortLabel,
  pickSenderAccount,
} from "../src/lib/account-display.ts";
import type { AccountColorTag, EmailAccountItem } from "../src/lib/api-client.ts";

/** 生成保留旧版字段的账号，用于检验缺少可选元数据的兼容行为。 */
function makeAccount(id: string, overrides?: Partial<EmailAccountItem>): EmailAccountItem {
  return {
    id,
    workspace_id: "ws-001",
    provider: "qq",
    email_address: `${id}@example.com`,
    auth_type: "imap",
    connection_status: "connected",
    ai_enabled: true,
    initial_cutoff_at: null,
    last_synced_at: null,
    created_at: "2026-11-27T00:00:00Z",
    updated_at: "2026-11-27T00:00:00Z",
    ...overrides,
  };
}

test("pickSenderAccount uses the connected preferred account before the default", () => {
  const accounts = [
    makeAccount("default", { is_default_sender: true }),
    makeAccount("requested"),
  ];
  assert.equal(pickSenderAccount(accounts, "requested"), "requested");
});

test("pickSenderAccount skips a disconnected or missing preference", () => {
  const accounts = [
    makeAccount("offline", { connection_status: "disconnected" }),
    makeAccount("first"),
    makeAccount("default", { is_default_sender: true }),
  ];
  assert.equal(pickSenderAccount(accounts, "offline"), "default");
  assert.equal(pickSenderAccount(accounts, "unknown"), "default");
});

test("pickSenderAccount falls back to the first connected account", () => {
  const offlineDefault = makeAccount("offline", {
    is_default_sender: true,
    connection_status: "disconnected",
  });
  assert.equal(pickSenderAccount([offlineDefault, makeAccount("first"), makeAccount("later")]), "first");
  assert.equal(pickSenderAccount([offlineDefault]), "");
  assert.equal(pickSenderAccount([]), "");
});

test("account badge palette supplies a label and light/dark classes for each allowed color", () => {
  assert.deepEqual(ACCOUNT_COLOR_TAGS, ["blue", "violet", "emerald", "amber", "rose", "slate"]);
  for (const tag of ACCOUNT_COLOR_TAGS) {
    assert.ok(ACCOUNT_COLOR_LABELS[tag].trim());
    const classes = getAccountColorClasses(tag);
    assert.match(classes, new RegExp(`\\bbg-${tag}-\\d+\\b`));
    assert.match(classes, new RegExp(`\\bdark:bg-${tag}-\\d+\\b`));
    assert.match(classes, new RegExp(`\\bdark:text-${tag}-\\d+\\b`));
  }
});

test("account badge uses the slate palette for missing and unrecognized values", () => {
  const fallback = getAccountColorClasses("slate");
  assert.equal(getAccountColorClasses(), fallback);
  assert.equal(getAccountColorClasses(null), fallback);
  assert.equal(getAccountColorClasses("bg-red-500" as AccountColorTag), fallback);
  assert.equal(getAccountColorClasses("__proto__" as AccountColorTag), fallback);
});

test("provider display helpers cover QQ, Gmail IMAP, Gmail OAuth and fallback values", () => {
  assert.equal(getProviderLabel("imap_qq"), "QQ 邮箱");
  assert.equal(getProviderLabel("imap_gmail"), "Gmail");
  assert.equal(getProviderLabel("gmail_oauth"), "Gmail (OAuth)");
  assert.equal(getProviderLabel(null), "邮箱");

  assert.equal(getProviderShortLabel("imap_qq"), "QQ");
  assert.equal(getProviderShortLabel("imap_gmail"), "Gmail");
  assert.equal(getProviderShortLabel("gmail_oauth"), "Gmail");
  assert.equal(getProviderShortLabel(undefined), "邮箱");

  assert.match(getProviderBadgeClasses("imap_qq"), /\bbg-sky-\d+\b/);
  assert.match(getProviderBadgeClasses("imap_gmail"), /\bbg-rose-\d+\b/);
  assert.equal(getProviderBadgeClasses("custom"), getAccountColorClasses("slate"));

  assert.equal(IMAP_PROVIDER_CONFIGS.imap_qq.connectingHost, "imap.qq.com");
  assert.equal(IMAP_PROVIDER_CONFIGS.imap_gmail.connectingHost, "imap.gmail.com");
  assert.ok(
    IMAP_PROVIDER_CONFIGS.imap_gmail.guideSteps.some((step) =>
      step.includes("[Gmail]/All Mail")
    )
  );
});

test("formatOAuthCallbackFeedback maps success and safe error reasons", () => {
  assert.equal(formatOAuthCallbackFeedback(null), null);
  const ok = formatOAuthCallbackFeedback("success");
  assert.equal(ok?.type, "ok");
  assert.match(ok?.text || "", /授权成功/);

  const invalidState = formatOAuthCallbackFeedback("error", "invalid_state");
  assert.equal(invalidState?.type, "err");
  assert.match(invalidState?.text || "", /过期|无效/);

  const mismatch = formatOAuthCallbackFeedback("error", "account_provider_mismatch");
  assert.equal(mismatch?.type, "err");
  assert.match(mismatch?.text || "", /其他方式/);

  const wrongGoogleAccount = formatOAuthCallbackFeedback("error", "oauth_account_mismatch");
  assert.match(wrongGoogleAccount?.text || "", /请选择原邮箱/);
  const missingTarget = formatOAuthCallbackFeedback("error", "oauth_target_unavailable");
  assert.match(missingTarget?.text || "", /刷新账号列表/);

  const unknown = formatOAuthCallbackFeedback("error", "unexpected_code");
  assert.equal(unknown?.type, "err");
  assert.match(unknown?.text || "", /unexpected_code/);
});
