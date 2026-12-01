import assert from "node:assert/strict";
import test from "node:test";

import {
  createComposeEditor,
  reduceComposeEditor,
  prepareSendContent,
  type ComposeEditorState,
  type ComposeInitialValues,
} from "../src/lib/compose-editor.ts";

const selectedReply: ComposeInitialValues = {
  accountId: "original-account",
  replyToMessageId: "original-message",
  to: '"Smith, Alex" <alex@example.com>',
  subject: "Re: 报价",
  assistantInstruction: "用英文询问周五能否确认交期",
};
const suggestion = {
  subject: "Re: Quotation",
  body_text: "Could you confirm the delivery date by Friday?",
  model_name: "test-model",
};

/** 发起一次真实的编辑器状态转换，保留该次请求用于模拟乱序回调。 */
function start(editor: ComposeEditorState) {
  const pending = reduceComposeEditor(editor, { type: "generate" });
  assert.equal(pending.generation.status, "pending");
  return { pending, request: pending.generation.request };
}

test("新信仅按指令生成候选，采用前不写原稿，姓名不会成为地址", () => {
  const editor = createComposeEditor({ assistantInstruction: "给 Alex 写封邮件" }, "default");
  assert.equal(editor.generation.status, "idle");
  const { pending, request } = start(editor);
  assert.deepEqual(request, { account_id: "default", instruction: "给 Alex 写封邮件" });
  const ready = reduceComposeEditor(pending, { type: "generated", request, result: suggestion });
  assert.equal(ready.generation.status, "candidate");
  assert.deepEqual(ready.draft, editor.draft);
  const adopted = reduceComposeEditor(ready, { type: "adopt" });
  assert.equal(adopted.draft.subject, suggestion.subject);
  assert.equal(adopted.draft.bodyText, suggestion.body_text);
  assert.equal(adopted.draft.to, "");
  assert.equal(adopted.draft.accountId, "default");
  assert.throws(() => prepareSendContent(adopted.draft), /收件人/);
});

test("回复与连续改稿每轮都绑定原邮件、原账号、选定语言及当时的正文", () => {
  const editor = createComposeEditor({ ...selectedReply, assistantLanguage: "en-US" }, "other");
  const { pending, request } = start(editor);
  assert.deepEqual(request, {
    account_id: "original-account", reply_to_message_id: "original-message", language: "en-US",
    instruction: "用英文询问周五能否确认交期", draft: { subject: "Re: 报价", body_text: "" },
  });
  const ready = reduceComposeEditor(pending, { type: "generated", request, result: suggestion });
  const adopted = reduceComposeEditor(ready, { type: "adopt" });
  const edited = reduceComposeEditor(adopted, {
    type: "edit", changes: { assistantInstruction: "再简短一点", bodyText: "My own revision." },
  });
  assert.deepEqual(start(edited).request, {
    account_id: "original-account", reply_to_message_id: "original-message", language: "en-US",
    instruction: "再简短一点", draft: { subject: "Re: Quotation", body_text: "My own revision." },
  });
  assert.equal(edited.draft.to, selectedReply.to);
});

test("保留普通回复的空指令入口，未绑定原账号的回复不能借用默认邮箱", () => {
  const reply = createComposeEditor({ ...selectedReply, assistantInstruction: "" }, "other");
  assert.ok(start(reply).request.instruction.trim());
  const unbound = createComposeEditor({ replyToMessageId: "original-message" }, "other");
  assert.equal(unbound.draft.accountId, "");
  assert.equal(reduceComposeEditor(unbound, { type: "generate" }).generation.status, "idle");
  const manual = createComposeEditor(null, "default");
  assert.equal(reduceComposeEditor(manual, { type: "generate" }).generation.status, "idle");
});

test("编辑主题、正文、指令、成稿语言或发件账号使旧请求与已展示候选失效", () => {
  const editor = createComposeEditor({ assistantInstruction: "润色", bodyText: "原稿" }, "default");
  const { pending, request } = start(editor);
  const ready = reduceComposeEditor(pending, { type: "generated", request, result: suggestion });
  for (const changes of [
    { subject: "手写主题" }, { bodyText: "刚刚听写" }, { assistantInstruction: "保留日期" },
    { assistantLanguage: "zh-CN" as const }, { accountId: "another-account" },
  ]) {
    for (const previous of [pending, ready]) {
      const edited = reduceComposeEditor(previous, { type: "edit", changes });
      const late = reduceComposeEditor(edited, { type: "generated", request, result: suggestion });
      assert.deepEqual(reduceComposeEditor(late, { type: "adopt" }).draft, { ...editor.draft, ...changes });
      assert.equal(late.generation.status, "idle");
    }
  }
});

test("取消、重试相同指令及舍弃候选后，迟到的成功或失败均不能恢复旧候选", () => {
  const first = start(createComposeEditor(selectedReply, ""));
  const cancelled = reduceComposeEditor(first.pending, { type: "discard" });
  const second = start(cancelled);
  assert.deepEqual(first.request, second.request);
  assert.notEqual(first.request, second.request);
  const late = reduceComposeEditor(second.pending, { type: "generated", request: first.request, result: suggestion });
  assert.equal(reduceComposeEditor(late, { type: "failed", request: first.request, message: "超时" }), second.pending);
  const ready = reduceComposeEditor(late, { type: "generated", request: second.request, result: suggestion });
  const discarded = reduceComposeEditor(ready, { type: "discard" });
  assert.equal(discarded.generation.status, "idle");
  assert.deepEqual(reduceComposeEditor(discarded, { type: "adopt" }).draft, first.pending.draft);
});

test("规则拦截、超时与无效响应都保留原稿，错误后仍可重试", () => {
  const { pending, request } = start(createComposeEditor({ ...selectedReply, bodyText: "手写原稿" }, ""));
  for (const message of ["命中本地规则", "模型超时"]) {
    const failed = reduceComposeEditor(pending, { type: "failed", request, message });
    assert.deepEqual(failed.generation, { status: "error", message });
    assert.deepEqual(failed.draft, pending.draft);
    assert.deepEqual(start(failed).request.draft, { subject: "Re: 报价", body_text: "手写原稿" });
  }
  const invalid = reduceComposeEditor(pending, {
    type: "generated", request, result: { ...suggestion, body_text: "   " },
  });
  assert.equal(invalid.generation.status, "error");
  assert.deepEqual(invalid.draft, pending.draft);
});

test("填写收件人与抄送不覆盖候选，采用只更新主题和正文", () => {
  const { pending, request } = start(createComposeEditor(selectedReply, ""));
  const edited = reduceComposeEditor(pending, {
    type: "edit", changes: { to: "verified@example.org", cc: "copy@example.org" },
  });
  const ready = reduceComposeEditor(edited, { type: "generated", request, result: suggestion });
  const adopted = reduceComposeEditor(ready, { type: "adopt" });
  assert.deepEqual(adopted.draft, { ...edited.draft, subject: suggestion.subject, bodyText: suggestion.body_text });
});

test("审批指纹沿用原字段、收件人顺序和正文空白，不随助手指令或成稿语言变化", () => {
  const editor = createComposeEditor({
    ...selectedReply, to: '"Smith, Alex" <alex@example.com>， second@example.net',
    cc: "cc@example.org", subject: " Re: 报价 ", bodyText: "正文\n",
  }, "");
  const expected = {
    accountId: "original-account", replyToMessageId: "original-message",
    toRecipients: ['"Smith, Alex" <alex@example.com>', "second@example.net"], ccRecipients: ["cc@example.org"],
    subject: "Re: 报价", bodyText: "正文\n",
  };
  assert.equal(JSON.stringify(prepareSendContent(editor.draft)), JSON.stringify(expected));
  const changed = reduceComposeEditor(editor, {
    type: "edit", changes: { assistantInstruction: "发送", assistantLanguage: "zh-CN" },
  });
  assert.equal(JSON.stringify(prepareSendContent(changed.draft)), JSON.stringify(expected));
  assert.notDeepEqual(prepareSendContent({ ...editor.draft, bodyText: "正文" }), expected);
  for (const changes of [{ to: "Alex" }, { cc: "另一个 Alex" }, { to: "ok@example.com, Alex" }]) {
    assert.throws(() => prepareSendContent({ ...editor.draft, ...changes }), /邮箱地址/);
  }
});
