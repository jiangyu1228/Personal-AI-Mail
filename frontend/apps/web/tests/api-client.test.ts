import assert from "node:assert/strict";
import test from "node:test";

import { createApiClient, MemorySessionStore } from "../src/lib/api-client.ts";
import {
  formatBytes,
  isTerminalSyncStatus,
  LatestRequestGate,
  parseFilenameFromDisposition,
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
