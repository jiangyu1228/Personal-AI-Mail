import assert from "node:assert/strict";
import test from "node:test";

import { clampAssistantPosition, formatAssistantDate, summarizeAssistantMatches } from "../src/lib/assistant-layout.ts";

test("移动浮窗时保留可见边距，截住超出窗口的拖动", () => {
  const viewport = { width: 1280, height: 800 };
  const panel = { width: 416, height: 380 };

  assert.deepEqual(clampAssistantPosition({ left: 140, top: 96 }, panel, viewport), {
    left: 140, top: 96,
  });
  assert.deepEqual(clampAssistantPosition({ left: -400, top: 900 }, panel, viewport), {
    left: 12, top: 408,
  });
  assert.deepEqual(clampAssistantPosition({ left: 1400, top: -40 }, panel, viewport), {
    left: 852, top: 12,
  });
});

test("搜索结果变高或窗口缩小时重新夹住浮窗，优先露出标题和顶部控件", () => {
  const viewport = { width: 800, height: 510 };
  const saved = { left: 700, top: 320 };

  assert.deepEqual(clampAssistantPosition(saved, { width: 416, height: 440 }, viewport), {
    left: 372, top: 58,
  });
  assert.deepEqual(clampAssistantPosition(saved, { width: 810, height: 520 }, viewport), {
    left: 12, top: 12,
  });
});

test("摘录分布逐封计数并保留旧列表中缺失的摘录，不夸大来源比例", () => {
  const matches = summarizeAssistantMatches([
    { match_excerpt: { source: "body", text: "项目报价" } },
    { match_excerpt: { source: "ai", text: "报价进度" } },
    { match_excerpt: { source: "body", text: "方案报价" } },
    { match_excerpt: { source: "subject", text: "第三轮报价" } },
    { match_excerpt: null },
    {},
  ]);

  assert.deepEqual(matches, [
    { source: "body", label: "正文", count: 2 },
    { source: "subject", label: "主题", count: 1 },
    { source: "ai", label: "AI 摘要", count: 1 },
    { source: "unlabeled", label: "无摘录", count: 2 },
  ]);
  assert.deepEqual(summarizeAssistantMatches([]), []);
});

test("紧凑时间格式化区分同年与跨年，并安全忽略无效时间", () => {
  const now = new Date(2026, 11, 2, 10, 0, 0);
  const sameYear = new Date(2026, 11, 1, 18, 5, 0).toISOString();
  const prevYear = new Date(2025, 4, 9, 8, 30, 0).toISOString();

  assert.equal(formatAssistantDate(sameYear, now), "12/01 18:05");
  assert.equal(formatAssistantDate(prevYear, now), "2025/05/09");
  assert.equal(formatAssistantDate(null, now), "");
  assert.equal(formatAssistantDate("not-a-date", now), "");
});
