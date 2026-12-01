import assert from "node:assert/strict";
import test from "node:test";

import { assistantDateBounds, parseAssistantSearch } from "../src/lib/assistant-search.ts";

const tuesday = new Date(2026, 11, 1, 9, 30);

test("中英文报价例句提取相同的发件人、附件和上一自然周", () => {
  for (const [text, query] of [
    ["找 Alex 上周发来的、带附件的报价邮件", "报价"],
    ["Find emails from Alex last week with attachments about quotes", "quotes"],
  ]) {
    assert.deepEqual(parseAssistantSearch(text, tuesday), {
      query, sender: "Alex", hasAttachment: true, dateFrom: "2026-11-23", dateTo: "2026-11-29",
    });
  }
});

test("引号内保留关键词原文，未知词、标点及单词中的相似字样可继续编辑", () => {
  assert.deepEqual(parseAssistantSearch("搜一下 “Project Falcon”"), { query: "Project Falcon" });
  assert.deepEqual(parseAssistantSearch('Find emails about "last week" C++ v2.1'), {
    query: "last week C++ v2.1",
  });
  assert.deepEqual(parseAssistantSearch("Project Falcon and roadmap Q4#7 100%_"), {
    query: "Project Falcon and roadmap Q4#7 100%_",
  });
  assert.deepEqual(parseAssistantSearch("last weekday fromages with attachmentsXYZ"), {
    query: "last weekday fromages with attachmentsXYZ",
  });
  assert.deepEqual(parseAssistantSearch(""), { query: "" });
});

test("有限规则识别中文姓名、英文邮箱和否定附件，同时保留剩余关键词", () => {
  assert.deepEqual(parseAssistantSearch("找张三上周发来的没有附件的发票邮件", tuesday), {
    query: "发票", sender: "张三", dateFrom: "2026-11-23", dateTo: "2026-11-29", hasAttachment: false,
  });
  assert.deepEqual(parseAssistantSearch("Find emails from Alex+ops@example.com yesterday without attachments about Q4 v2", tuesday), {
    query: "Q4 v2", sender: "Alex+ops@example.com", dateFrom: "2026-11-30", dateTo: "2026-11-30", hasAttachment: false,
  });
  assert.deepEqual(parseAssistantSearch('Find emails from "Alex Chen" about research and development'), {
    query: "research and development", sender: "Alex Chen",
  });
});

test("相互矛盾的条件返回可选择的值，未冲突的词继续保留", () => {
  const result = parseAssistantSearch(
    "Find emails from Alex or from Bea last week or this week with attachments or without attachments about quotes",
    tuesday,
  );
  assert.equal(result.query, "quotes");
  assert.equal(result.sender, undefined);
  assert.equal(result.hasAttachment, undefined);
  assert.equal(result.dateFrom, undefined);
  assert.equal(result.dateTo, undefined);
  assert.equal(result.conflicts?.length, 3);
  assert.ok(result.conflicts.some((choice) => choice.includes("Alex") && choice.includes("Bea")));
  assert.ok(result.conflicts.some((choice) => choice.includes("2026-11-23") && choice.includes("2026-11-30")));
  assert.ok(result.conflicts.some((choice) => choice.includes("有附件") && choice.includes("无附件")));

  const chinese = parseAssistantSearch("找上周有附件或无附件的报价邮件", tuesday);
  assert.equal(chinese.query, "报价");
  assert.equal(chinese.dateFrom, "2026-11-23");
  assert.equal(chinese.dateTo, "2026-11-29");
  assert.equal(chinese.hasAttachment, undefined);
  assert.equal(chinese.conflicts?.length, 1);
});

test("同义条件去重，重叠日期取交集，自然周跨年并以周一开头", () => {
  assert.deepEqual(parseAssistantSearch("找上周 last week 有附件 with attachments 的报价邮件", new Date(2027, 0, 3)), {
    query: "报价", dateFrom: "2026-12-21", dateTo: "2026-12-27", hasAttachment: true,
  });
  assert.deepEqual(parseAssistantSearch("Find emails from last week", new Date(2027, 0, 4)), {
    query: "", dateFrom: "2026-12-28", dateTo: "2027-01-03",
  });
  assert.deepEqual(parseAssistantSearch("找本周今天的邮件", tuesday), {
    query: "", dateFrom: "2026-12-01", dateTo: "2026-12-01",
  });
});

test("本地日期边界覆盖上海午夜和夏令时切换日的最后一微秒", (context) => {
  const originalTimezone = process.env.TZ;
  context.after(() => {
    if (originalTimezone === undefined) delete process.env.TZ;
    else process.env.TZ = originalTimezone;
  });
  process.env.TZ = "Asia/Shanghai";
  assert.deepEqual(parseAssistantSearch("今天", new Date("2026-11-30T16:15:00Z")), {
    query: "", dateFrom: "2026-12-01", dateTo: "2026-12-01",
  });
  assert.deepEqual(assistantDateBounds("2026-11-23", "2026-11-29"), {
    dateFrom: "2026-11-22T16:00:00.000Z", dateTo: "2026-11-29T15:59:59.999999Z",
  });
  process.env.TZ = "America/New_York";
  assert.deepEqual(assistantDateBounds("2026-03-08", "2026-03-08"), {
    dateFrom: "2026-03-08T05:00:00.000Z", dateTo: "2026-03-09T03:59:59.999999Z",
  });
  assert.deepEqual(assistantDateBounds("2026-11-01", "2026-11-01"), {
    dateFrom: "2026-11-01T04:00:00.000Z", dateTo: "2026-11-02T04:59:59.999999Z",
  });
  assert.deepEqual(assistantDateBounds("", "2026-11-01"), { dateTo: "2026-11-02T04:59:59.999999Z" });
  assert.deepEqual(assistantDateBounds("2026-11-01", ""), { dateFrom: "2026-11-01T04:00:00.000Z" });
  assert.deepEqual(assistantDateBounds("2026-02-30", "not a date"), {});
  assert.deepEqual(assistantDateBounds("", ""), {});
});
