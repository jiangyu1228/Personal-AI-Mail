import assert from "node:assert/strict";
import test from "node:test";

import { createApiClient, MemorySessionStore } from "../src/lib/api-client.ts";
import type { EmailAccountItem, SyncRunItem } from "../src/lib/api-client.ts";
import * as mailFormat from "../src/lib/format.ts";
import {
  buildHighlightSegments,
  extractReplyAddress,
  formatBytes,
  isTerminalSyncStatus,
  LatestRequestGate,
  parseFilenameFromDisposition,
  splitRecipientInput,
  splitSearchTerms,
} from "../src/lib/format.ts";

test("apiClient attaches bearer + workspace headers and refreshes on 401", async () => {
  const store = new MemorySessionStore({
    accessToken: "expired-access",
    refreshToken: "valid-refresh",
    workspaceId: "ws-001",
  });

  const calls: Array<{ url: string; auth: string | null; ws: string | null }> = [];

  const fakeFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const headers = new Headers(init?.headers);
    calls.push({
      url,
      auth: headers.get("Authorization"),
      ws: headers.get("X-Workspace-Id"),
    });

    if (url.endsWith("/auth/refresh")) {
      return new Response(
        JSON.stringify({
          access_token: "fresh-access",
          refresh_token: "fresh-refresh",
          token_type: "bearer",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    if (headers.get("Authorization") === "Bearer expired-access") {
      return new Response(JSON.stringify({ detail: "Token expired" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      });
    }

    return new Response(JSON.stringify([]), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    sessionStore: store,
    fetchImpl: fakeFetch,
  });

  const accounts = await client.listAccounts();
  assert.deepEqual(accounts, []);
  assert.equal(calls.length, 3);
  assert.equal(calls[0].auth, "Bearer expired-access");
  assert.equal(calls[0].ws, "ws-001");
  assert.equal(calls[2].auth, "Bearer fresh-access");
  assert.equal(store.getAccessToken(), "fresh-access");
});

test("formatBytes and Content-Disposition UTF-8 filename parser", () => {
  assert.equal(formatBytes(512), "512 B");
  assert.equal(formatBytes(2048), "2.0 KB");
  assert.equal(
    parseFilenameFromDisposition(
      "attachment; filename*=UTF-8''%E9%A1%B9%E7%9B%AE%E8%AF%B4%E6%98%8E_5.txt",
      "fallback.bin"
    ),
    "项目说明_5.txt"
  );
});

test("terminal sync status and LatestRequestGate prevent stale detail race", () => {
  assert.equal(isTerminalSyncStatus("pending"), false);
  assert.equal(isTerminalSyncStatus("running"), false);
  assert.equal(isTerminalSyncStatus("completed"), true);
  assert.equal(isTerminalSyncStatus("failed"), true);

  const gate = new LatestRequestGate();
  const ticket1 = gate.next();
  const ticket2 = gate.next();
  assert.equal(gate.isLatest(ticket1), false);
  assert.equal(gate.isLatest(ticket2), true);
});

test("apiClient supports AI filter queries, rules CRUD and message reanalysis", async () => {
  const store = new MemorySessionStore({
    accessToken: "token-ok",
    workspaceId: "ws-001",
  });
  const requests: Array<{ url: string; method: string }> = [];

  const fakeFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    requests.push({ url, method });

    if (url.includes("/mail/messages?")) {
      return new Response(
        JSON.stringify({ items: [], total: 0, page: 1, page_size: 20 }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (url.endsWith("/ai/rules/import-defaults")) {
      return new Response(
        JSON.stringify({ created_count: 4, total_rules: 4 }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (url.endsWith("/ai/messages/msg-1/analyze")) {
      return new Response(
        JSON.stringify({
          id: "ana-1",
          workspace_id: "ws-001",
          message_id: "msg-1",
          category: "工作",
          summary: "一句话摘要",
          action_items: [{ title: "跟进", due_hint: null }],
          model_name: "gpt-4o-mini",
          status: "completed",
          created_at: "2026-11-26T00:00:00Z",
          updated_at: "2026-11-26T00:00:00Z",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (method === "DELETE") {
      return new Response(null, { status: 204 });
    }
    return new Response(JSON.stringify({}), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    sessionStore: store,
    fetchImpl: fakeFetch,
  });

  await client.listMessages({ aiCategory: "工作", aiStatus: "completed" });
  assert.ok(requests[0].url.includes("ai_category=%E5%B7%A5%E4%BD%9C"));
  assert.ok(requests[0].url.includes("ai_status=completed"));

  const imp = await client.importDefaultAIRules();
  assert.equal(imp.created_count, 4);

  const analysis = await client.reanalyzeMessage("msg-1");
  assert.equal(analysis.category, "工作");

  await client.deleteAIRule("rule-1");
  assert.equal(requests[requests.length - 1].method, "DELETE");
});

test("apiClient supports M3 reply draft and send-mail approval lifecycle", async () => {
  const store = new MemorySessionStore({
    accessToken: "token-ok",
    workspaceId: "ws-001",
  });
  const requests: Array<{ url: string; method: string; body?: string }> = [];

  const fakeFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? init.body : undefined;
    requests.push({ url, method, body });

    if (url.endsWith("/ai/messages/msg-1/draft-reply")) {
      return new Response(
        JSON.stringify({
          subject: "Re: 测试主题",
          body_text: "您好，收到您的邮件。",
          model_name: "gpt-4o-mini",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (url.endsWith("/approvals/send-mail")) {
      return new Response(
        JSON.stringify({
          id: "app-1",
          workspace_id: "ws-001",
          action_type: "send_mail",
          status: "pending",
          payload: {
            account_id: "acc-1",
            account_email: "owner@qq.com",
            to_recipients: ["bob@example.com"],
            cc_recipients: [],
            subject: "Re: 测试主题",
            body_text: "您好，收到您的邮件。",
          },
          executed_at: null,
          created_at: "2026-11-26T00:00:00Z",
          updated_at: "2026-11-26T00:00:00Z",
        }),
        { status: 201, headers: { "Content-Type": "application/json" } }
      );
    }
    if (url.endsWith("/approvals/app-1/approve")) {
      return new Response(
        JSON.stringify({
          id: "app-1",
          workspace_id: "ws-001",
          action_type: "send_mail",
          status: "executed",
          payload: { sent_message_id: "<123@qq.com>" },
          executed_at: "2026-11-26T00:01:00Z",
          created_at: "2026-11-26T00:00:00Z",
          updated_at: "2026-11-26T00:01:00Z",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify([]), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    sessionStore: store,
    fetchImpl: fakeFetch,
  });

  const draft = await client.draftReply("msg-1", "确认收到");
  assert.equal(draft.subject, "Re: 测试主题");

  const pending = await client.createSendMailApproval({
    idempotency_key: "idem-1",
    account_id: "acc-1",
    to_recipients: ["bob@example.com"],
    cc_recipients: [],
    subject: draft.subject,
    body_text: draft.body_text,
  });
  assert.equal(pending.status, "pending");

  const executed = await client.approveApproval("app-1");
  assert.equal(executed.status, "executed");

  await client.listApprovals("executed");
  assert.ok(requests[requests.length - 1].url.includes("status=executed"));
});

test("splitRecipientInput preserves quoted commas and extractReplyAddress picks trailing real address", () => {
  assert.deepEqual(
    splitRecipientInput(
      '"Amazon.com, Inc." <auto@amazon.com>, lisi@example.com；wangwu@example.com'
    ),
    [
      '"Amazon.com, Inc." <auto@amazon.com>',
      "lisi@example.com",
      "wangwu@example.com",
    ]
  );

  assert.equal(
    extractReplyAddress("Boss <attacker@evil.com> <boss@company.com>"),
    "boss@company.com"
  );
  assert.equal(
    extractReplyAddress("Amazon.com, Inc. <auto@amazon.com>"),
    "auto@amazon.com"
  );
});

test("apiClient supports M4 advanced mail filters, stats, batch actions and delete approval", async () => {
  const store = new MemorySessionStore({
    accessToken: "token-ok",
    workspaceId: "ws-001",
  });
  const requests: Array<{ url: string; method: string; body?: string }> = [];

  const fakeFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? init.body : undefined;
    requests.push({ url, method, body });

    if (url.includes("/mail/messages?")) {
      return new Response(
        JSON.stringify({ items: [], total: 0, page: 1, page_size: 20 }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (url.endsWith("/mail/stats")) {
      return new Response(
        JSON.stringify({
          total: 10,
          unread: 3,
          starred: 2,
          trash: 1,
          blocked_count: 1,
          by_account: [{ account_id: "acc-1", total: 10, unread: 3 }],
          by_ai_category: { 工作: 4 },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (url.endsWith("/mail/messages/batch")) {
      return new Response(
        JSON.stringify({
          action: "move_to_trash",
          affected_count: 2,
          requested_count: 2,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (url.endsWith("/approvals/delete-mail")) {
      return new Response(
        JSON.stringify({
          id: "del-app-1",
          workspace_id: "ws-001",
          action_type: "delete_mail",
          status: "pending",
          payload: {
            message_ids: ["m-1"],
            messages: [{ id: "m-1", subject: "旧邮件", sender: "a@b.com" }],
            sync_remote_trash: true,
          },
          executed_at: null,
          created_at: "2026-11-27T00:00:00Z",
          updated_at: "2026-11-27T00:00:00Z",
        }),
        { status: 201, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    sessionStore: store,
    fetchImpl: fakeFetch,
  });

  await client.listMessages({
    onlyDeleted: true,
    sender: "boss@corp.com",
    hasAttachment: true,
    dateFrom: "2026-11-01T00:00:00Z",
    dateTo: "2026-11-27T23:59:59Z",
    searchScope: "ai",
    sortBy: "received_at_asc",
    q: "季度 预算",
  });
  assert.ok(requests[0].url.includes("only_deleted=true"));
  assert.ok(requests[0].url.includes("sender=boss%40corp.com"));
  assert.ok(requests[0].url.includes("has_attachment=true"));
  assert.ok(requests[0].url.includes("search_scope=ai"));
  assert.ok(requests[0].url.includes("sort_by=received_at_asc"));

  const stats = await client.getMailStats();
  assert.equal(stats.trash, 1);
  assert.equal(stats.unread, 3);

  const batch = await client.batchMailAction({
    message_ids: ["m-1", "m-2"],
    action: "move_to_trash",
  });
  assert.equal(batch.affected_count, 2);

  const delApproval = await client.createDeleteMailApproval({
    idempotency_key: "del-idem-1",
    message_ids: ["m-1"],
    sync_remote_trash: true,
  });
  assert.equal(delApproval.action_type, "delete_mail");
  assert.equal(delApproval.status, "pending");
});

test("updateAccount sends a PATCH without dropping null or false fields", async () => {
  const updated: EmailAccountItem = {
    id: "acc-1",
    workspace_id: "ws-001",
    provider: "qq",
    email_address: "owner@example.com",
    auth_type: "imap",
    connection_status: "connected",
    ai_enabled: false,
    initial_cutoff_at: null,
    last_synced_at: null,
    created_at: "2026-11-27T00:00:00Z",
    updated_at: "2026-11-27T00:00:00Z",
    display_name: null,
    color_tag: null,
    is_default_sender: true,
  };
  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    fetchImpl: async (input, init) => {
      assert.equal(String(input), "http://localhost:8000/accounts/acc-1");
      assert.equal(init?.method, "PATCH");
      assert.equal(new Headers(init?.headers).get("Content-Type"), "application/json");
      assert.deepEqual(JSON.parse(String(init?.body)), {
        display_name: null,
        color_tag: null,
        ai_enabled: false,
        is_default_sender: true,
      });
      return Response.json(updated);
    },
  });

  assert.deepEqual(
    await client.updateAccount("acc-1", {
      display_name: null,
      color_tag: null,
      ai_enabled: false,
      is_default_sender: true,
    }),
    updated
  );
});

test("triggerAllSync returns started runs and skipped accounts", async () => {
  const run: SyncRunItem = {
    id: "run-1",
    workspace_id: "ws-001",
    account_id: "acc-1",
    mode: "incremental",
    status: "pending",
    progress: { total: 0, processed: 0, saved: 0 },
    error_code: null,
    created_at: "2026-11-27T00:00:00Z",
    finished_at: null,
  };
  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    fetchImpl: async (input, init) => {
      assert.equal(String(input), "http://localhost:8000/sync/trigger-all");
      assert.equal(init?.method, "POST");
      assert.equal(init?.body, undefined);
      return Response.json({
        triggered: [run],
        skipped: [{ account_id: "acc-2", reason: "sync_already_running" }],
      });
    },
  });

  const result = await client.triggerAllSync();
  assert.equal(result.triggered[0].id, "run-1");
  assert.deepEqual(result.skipped, [{ account_id: "acc-2", reason: "sync_already_running" }]);
});

test("getMailStats supports aborting an in-flight request", async () => {
  const controller = new AbortController();
  const client = createApiClient({
    fetchImpl: async (input, init) => {
      assert.equal(new URL(String(input)).pathname, "/mail/stats");
      assert.equal(init?.signal, controller.signal);
      return new Promise<Response>((_resolve, reject) => {
        controller.signal.addEventListener("abort", () => reject(controller.signal.reason), {
          once: true,
        });
      });
    },
  });

  const stats = client.getMailStats(controller.signal);
  controller.abort();
  await assert.rejects(stats, { name: "AbortError" });
});

test("listMessages forwards the signal while preserving filter and pagination parameters", async () => {
  const controller = new AbortController();
  const client = createApiClient({
    fetchImpl: async (input, init) => {
      const url = new URL(String(input));
      assert.equal(url.pathname, "/mail/messages");
      assert.deepEqual([...url.searchParams], [
        ["account_id", "acc-1"],
        ["is_read", "false"],
        ["page", "2"],
        ["page_size", "10"],
      ]);
      assert.equal(init?.signal, controller.signal);
      return new Promise<Response>((_resolve, reject) => {
        controller.signal.addEventListener("abort", () => reject(controller.signal.reason), {
          once: true,
        });
      });
    },
  });

  const messages = client.listMessages({
    accountId: "acc-1",
    isRead: false,
    page: 2,
    pageSize: 10,
    signal: controller.signal,
  });
  controller.abort();
  await assert.rejects(messages, { name: "AbortError" });
});

test("切换搜索模式和页码时保留查询范围，语义搜索发送所选排序", async () => {
  const requests: URLSearchParams[] = [];
  const client = createApiClient({ fetchImpl: async (input) => {
    requests.push(new URL(String(input)).searchParams);
    return Response.json({ items: [], total: 0, page: 1, page_size: 20 });
  } });
  const q = "someone asked me to join their event";
  const filters = { q, searchScope: "body" as const, sender: "Alex", hasAttachment: false };
  await client.listMessages(filters);
  await client.listMessages({ ...filters, searchMode: "semantic", sortBy: "relevance" });
  await client.listMessages({ ...filters, searchMode: "semantic", sortBy: "received_at_desc", page: 2 });
  await client.listMessages({ ...filters, searchMode: "semantic", sortBy: "received_at_asc" });
  await client.listMessages({ ...filters, searchMode: "keyword", sortBy: "received_at_desc" });
  await client.listMessages({ ...filters, q: " ", searchMode: "semantic", sortBy: "relevance" });
  assert.deepEqual(requests.map((params) => [
    params.get("search_mode"), params.get("sort_by"), params.get("page"), params.get("q"),
  ]), [
    [null, null, "1", q],
    ["semantic", "relevance", "1", q],
    ["semantic", "received_at_desc", "2", q],
    ["semantic", "received_at_asc", "1", q],
    [null, null, "1", q],
    [null, null, "1", null],
  ]);
  for (const params of requests) {
    assert.equal(params.get("search_scope"), "body");
    assert.equal(params.get("sender"), "Alex");
    assert.equal(params.get("has_attachment"), "false");
  }
});

test("有查询才按相关度排序，切换模式和移除内容时尊重用户选择的日期顺序", () => {
  assert.equal(mailFormat.resolveMailSortBy("邀请", "keyword"), "received_at_desc");
  assert.equal(mailFormat.resolveMailSortBy("邀请", "semantic"), "relevance");
  assert.equal(mailFormat.resolveMailSortBy("邀请", "semantic", "received_at_desc"), "received_at_desc");
  assert.equal(mailFormat.resolveMailSortBy("邀请", "semantic", "received_at_asc"), "received_at_asc");
  assert.equal(mailFormat.resolveMailSortBy("邀请", "keyword", "relevance"), "received_at_desc");
  assert.equal(mailFormat.resolveMailSortBy("", "semantic", "relevance"), "received_at_desc");
});

test("getMessageDetail aborts when the selected message changes", async () => {
  const controller = new AbortController();
  const client = createApiClient({
    fetchImpl: async (input, init) => {
      assert.equal(new URL(String(input)).pathname, "/mail/messages/msg-1");
      assert.equal(init?.signal, controller.signal);
      return new Promise<Response>((_resolve, reject) => {
        controller.signal.addEventListener("abort", () => reject(controller.signal.reason), {
          once: true,
        });
      });
    },
  });

  const detail = client.getMessageDetail("msg-1", controller.signal);
  controller.abort();
  await assert.rejects(detail, { name: "AbortError" });
});

test("getMessageDetail reports cancellation while reading an HTTP error body", async () => {
  const controller = new AbortController();
  const reading = Promise.withResolvers<void>();
  const response = new Response(new ReadableStream({
    pull(stream) {
      reading.resolve();
      controller.signal.addEventListener("abort", () => stream.error(controller.signal.reason), {
        once: true,
      });
    },
  }, { highWaterMark: 0 }), { status: 404 });
  const client = createApiClient({ fetchImpl: async () => response });

  const detail = client.getMessageDetail("msg-1", controller.signal);
  await reading.promise;
  controller.abort();
  await assert.rejects(detail, { name: "AbortError" });
});

test("splitSearchTerms and buildHighlightSegments handle regex meta chars and max terms safely", () => {
  assert.deepEqual(
    splitSearchTerms("  a  b   c d e f g "),
    ["a", "b", "c", "d", "e"]
  );
  assert.deepEqual(splitSearchTerms("   "), []);

  const segs = buildHighlightSegments(
    "项目 [Q4+预算]? 已确认 (Test)",
    ["[q4+预算]?", "(test)"]
  );
  assert.deepEqual(segs, [
    { text: "项目 ", matched: false },
    { text: "[Q4+预算]?", matched: true },
    { text: " 已确认 ", matched: false },
    { text: "(Test)", matched: true },
  ]);

  assert.deepEqual(buildHighlightSegments("纯文本内容", []), [
    { text: "纯文本内容", matched: false },
  ]);
});

test("语义摘录优先高亮服务端返回的原文词并按字面处理特殊字符", () => {
  const excerpt = "约我参加 [邀约]+，原文还有邀约和约我。";
  assert.deepEqual(buildHighlightSegments(excerpt, ["约我"], "[邀约]+"), [
    { text: "约我参加 ", matched: false },
    { text: "[邀约]+", matched: true },
    { text: "，原文还有邀约和约我。", matched: false },
  ]);
  assert.deepEqual(buildHighlightSegments("有人邀请", ["邀请"], null), [
    { text: "有人", matched: false }, { text: "邀请", matched: true },
  ]);
});

test("apiClient supports needs_reconciliation listing and manual reconcileApproval", async () => {
  const store = new MemorySessionStore({
    accessToken: "token-ok",
    workspaceId: "ws-001",
  });
  const requests: Array<{ url: string; method: string; body?: string }> = [];

  const fakeFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? init.body : undefined;
    requests.push({ url, method, body });

    if (url.endsWith("/approvals/app-stalled-1/reconcile")) {
      return new Response(
        JSON.stringify({
          id: "app-stalled-1",
          workspace_id: "ws-001",
          action_type: "send_mail",
          status: "executed",
          payload: {
            execution: {
              attempt: 1,
              stage: "remote_io_started",
              started_at: "2026-11-27T07:00:00Z",
              completed_remote_batches: [],
            },
            reconciled_at: "2026-11-27T07:10:00Z",
            reconcile_resolution: "mark_executed",
            reconcile_note: "已核对 QQ 发件箱确认已发出",
            error_code: null,
          },
          executed_at: "2026-11-27T07:10:00Z",
          created_at: "2026-11-27T07:00:00Z",
          updated_at: "2026-11-27T07:10:00Z",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify([]), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    sessionStore: store,
    fetchImpl: fakeFetch,
  });

  await client.listApprovals("needs_reconciliation");
  assert.ok(requests[0].url.includes("status=needs_reconciliation"));

  const reconciled = await client.reconcileApproval("app-stalled-1", {
    resolution: "mark_executed",
    note: "  已核对 QQ 发件箱确认已发出  ",
  });
  assert.equal(reconciled.status, "executed");
  assert.equal(reconciled.payload.reconcile_note, "已核对 QQ 发件箱确认已发出");
  assert.equal(requests[1].method, "POST");
  assert.deepEqual(JSON.parse(requests[1].body || "{}"), {
    resolution: "mark_executed",
    note: "已核对 QQ 发件箱确认已发出",
  });
});

test("bindImapAccount supports optional provider for Gmail and preserves legacy QQ payload", async () => {
  const store = new MemorySessionStore({
    accessToken: "token-ok",
    workspaceId: "ws-001",
  });
  const bodies: Array<Record<string, unknown>> = [];

  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    sessionStore: store,
    fetchImpl: async (input, init) => {
      assert.equal(String(input), "http://localhost:8000/accounts/imap");
      assert.equal(init?.method, "POST");
      const parsed = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
      bodies.push(parsed);
      return Response.json(
        {
          id: "acc-gmail-1",
          workspace_id: "ws-001",
          provider: (parsed.provider as string) || "imap_qq",
          email_address: parsed.email_address,
          auth_type: "app_password",
          connection_status: "connected",
          ai_enabled: parsed.ai_enabled,
          initial_cutoff_at: null,
          last_synced_at: null,
          created_at: "2026-11-28T00:00:00Z",
          updated_at: "2026-11-28T00:00:00Z",
        },
        { status: 201 }
      );
    },
  });

  const gmail = await client.bindImapAccount({
    provider: "imap_gmail",
    email_address: "alice@gmail.com",
    auth_code: "abcd efgh ijkl mnop",
    ai_enabled: true,
    sync_months: 3,
  });
  assert.equal(gmail.provider, "imap_gmail");
  assert.equal(bodies[0].provider, "imap_gmail");

  const legacy = await client.bindImapAccount({
    email_address: "bob@qq.com",
    auth_code: "1234567890abcdef",
    ai_enabled: true,
    sync_months: 3,
  });
  assert.equal(legacy.provider, "imap_qq");
  assert.equal("provider" in bodies[1], false);
});

test("apiClient requests Gmail launch tickets in the current workspace and supports targeted reauthorization", async () => {
  const store = new MemorySessionStore({
    accessToken: "token-ok",
    workspaceId: "ws-001",
  });
  const requestedUrls: string[] = [];
  const proof = "b".repeat(64);

  const client = createApiClient({
    baseUrl: "http://localhost:8000",
    sessionStore: store,
    fetchImpl: async (input, init) => {
      const url = String(input);
      requestedUrls.push(url);
      if (url.endsWith("/accounts/capabilities")) {
        return Response.json({ gmail_oauth_enabled: true });
      }
      const headers = new Headers(init?.headers);
      assert.equal(headers.get("Authorization"), "Bearer token-ok");
      assert.equal(headers.get("X-Workspace-Id"), "ws-001");
      assert.equal(headers.get("X-OAuth-Browser-Proof"), proof);
      return Response.json({
        authorize_url: "http://localhost:8000/accounts/gmail/oauth/launch",
        launch_ticket: "one-time-ticket",
        state_expires_in: 600,
      });
    },
  });

  const cap = await client.getAccountCapabilities();
  assert.equal(cap.gmail_oauth_enabled, true);

  const auth = await client.getGmailOAuthAuthorizeUrl(proof, {
    ai_enabled: false,
    sync_months: 6,
  });
  assert.equal(auth.authorize_url, "http://localhost:8000/accounts/gmail/oauth/launch");
  assert.equal(auth.launch_ticket, "one-time-ticket");
  assert.equal(auth.state_expires_in, 600);
  assert.equal(
    requestedUrls[1],
    "http://localhost:8000/accounts/gmail/oauth/authorize?ai_enabled=false&sync_months=6"
  );
  await client.getGmailOAuthAuthorizeUrl(proof, { account_id: "gmail-account" });
  assert.equal(
    requestedUrls[2],
    "http://localhost:8000/accounts/gmail/oauth/authorize?account_id=gmail-account"
  );
});
