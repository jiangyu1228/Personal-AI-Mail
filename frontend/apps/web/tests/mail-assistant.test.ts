import assert from "node:assert/strict";
import test from "node:test";

import { createApiClient, MemorySessionStore } from "../src/lib/api-client.ts";
import * as actions from "../src/lib/assistant-actions.ts";

test("the assistant recognizes bilingual requests and leaves ambiguous or high-impact input for the user", () => {
  const cases = [
    ["找 Alex 上周发来的、带附件的报价邮件", "search"],
    ["Find emails from Alex about replies", "search"],
    ["给 Alex 写封英文邮件", "compose"],
    ["Compose a note to Alex", "compose"],
    ["用英文回复他，问能否周五交货", "reply"],
    ["Reply in English and ask about delivery", "reply"],
    ["再简短一点", "revise"],
    ["Make it shorter", "revise"],
    ["处理一下 Alex 的邮件", null],
    ["Send this email now", null],
    ["删除这封邮件", null],
  ];
  for (const [input, expected] of cases) {
    assert.equal(actions.detectAssistantAction(input!), expected, input!);
  }
});

test("reply and revision retain the intended draft even if a different email is being read", () => {
  assert.equal(actions.draftDisposition("reply", null, "first"), "start");
  assert.equal(actions.draftDisposition("reply", { replyToMessageId: "first" }, "second"), "replace");
  assert.equal(actions.draftDisposition("reply", { replyToMessageId: "first" }, "first"), "resume");
  assert.equal(actions.draftDisposition("reply", { replyToMessageId: "first" }, null), "select-message");
  assert.equal(actions.draftDisposition("revise", { replyToMessageId: "first" }, "second"), "resume");
  assert.equal(actions.draftDisposition("compose", { replyToMessageId: null }, null), "replace");
  assert.equal(actions.draftDisposition("revise", null, "first"), "select-draft");
});

test("only an unambiguous explicitly addressed email is prefilled", () => {
  assert.equal(actions.explicitRecipient("Write an email to Alex"), "");
  assert.equal(actions.explicitRecipient("Email about invoices from alex@example.test"), "");
  assert.equal(actions.explicitRecipient("请给 alex+work@example.test 写信确认交期"), "alex+work@example.test");
  assert.equal(actions.explicitRecipient("Write to alex@example.test and bob@example.test"), "");
});

test("a compose request uses the scoped draft endpoint and never creates an approval", async () => {
  const calls: string[] = [];
  const request = { account_id: "account-a", instruction: "用英文回复", language: "en-US" as const,
    reply_to_message_id: "mail-a", draft: { subject: "旧主题", body_text: "手工修改" } };
  const client = createApiClient({
    baseUrl: "http://mail.test",
    sessionStore: new MemorySessionStore({ accessToken: "test", refreshToken: "test", workspaceId: "work-a" }),
    fetchImpl: async (url, init) => {
      calls.push(String(url));
      assert.equal(new Headers(init?.headers).get("X-Workspace-Id"), "work-a");
      assert.deepEqual(JSON.parse(String(init?.body)), request);
      return Response.json({ subject: "Re: delivery", body_text: "Can you confirm?", model_name: "fixture" });
    },
  });
  const result = await client.composeDraft(request);
  assert.equal(result.body_text, "Can you confirm?");
  assert.deepEqual(calls, ["http://mail.test/ai/drafts/compose"]);
});
