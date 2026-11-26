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
