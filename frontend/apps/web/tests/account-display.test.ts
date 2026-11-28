import assert from "node:assert/strict";
import test from "node:test";

import {
  ACCOUNT_COLOR_LABELS,
  ACCOUNT_COLOR_TAGS,
  getAccountColorClasses,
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
