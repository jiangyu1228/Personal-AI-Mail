import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";

import { BrowserSessionStore, createApiClient, MemorySessionStore } from "../src/lib/api-client.ts";

/** 模拟共享浏览器存储，允许在指定写入时插入另一标签页的操作。 */
function simulateBrowser(t: TestContext, values = new Map<string, string>()) {
  let reloads = 0;
  const browser = Object.assign(new EventTarget(), {
    crypto: globalThis.crypto,
    localStorage: {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => { values.set(key, value); },
      removeItem: (key: string) => { values.delete(key); },
    },
    location: { reload: () => { reloads += 1; }, pathname: "/" },
  });
  Object.defineProperty(globalThis, "window", { value: browser, configurable: true });
  t.after(() => Reflect.deleteProperty(globalThis, "window"));
  return { browser, getReloads: () => reloads };
}

test("registration uses public auth requests and adopts only a workspace on the new profile", async () => {
  const store = new MemorySessionStore({
    accessToken: "old-access", refreshToken: "old-refresh", workspaceId: "old-workspace",
  });
  const paths: string[] = [];
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input, init) => {
      const path = new URL(String(input)).pathname;
      const headers = new Headers(init?.headers);
      paths.push(path);
      if (path === "/auth/capabilities" || path === "/auth/register") {
        assert.equal(headers.has("Authorization"), false);
        assert.equal(headers.has("X-Workspace-Id"), false);
        if (path === "/auth/capabilities") return Response.json({ self_register_enabled: true });
        assert.equal(init?.method, "POST");
        assert.deepEqual(JSON.parse(String(init?.body)), {
          email: "new@example.com", password: "test-pass",
        });
        return Response.json({ access_token: "new-access", refresh_token: "new-refresh" });
      }
      assert.equal(headers.get("Authorization"), "Bearer new-access");
      if (path === "/auth/me") {
        assert.equal(headers.has("X-Workspace-Id"), false);
        return Response.json({ workspaces: [{ id: "new-workspace" }] });
      }
      assert.equal(path, "/accounts");
      assert.equal(headers.get("X-Workspace-Id"), "new-workspace");
      return Response.json([]);
    },
  });

  assert.equal((await client.getAuthCapabilities()).self_register_enabled, true);
  assert.equal((await client.register(" new@example.com ", "test-pass")).workspaces[0].id, "new-workspace");
  assert.equal(store.getRefreshToken(), "new-refresh");
  assert.equal(store.getWorkspaceId(), "new-workspace");
  assert.deepEqual(await client.listAccounts(), []);
  assert.deepEqual(paths, ["/auth/capabilities", "/auth/register", "/auth/me", "/accounts"]);
});

test("registration rejection leaves the existing session intact and never refreshes it", async () => {
  const store = new MemorySessionStore({
    accessToken: "old-access", refreshToken: "old-refresh", workspaceId: "old-workspace",
  });
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input) => {
      assert.equal(new URL(String(input)).pathname, "/auth/register");
      return Response.json({ error: { code: "self_registration_disabled", message: "closed" } }, { status: 403 });
    },
  });
  await assert.rejects(client.register("new@example.com", "test-pass"), { code: "self_registration_disabled" });
  assert.equal(store.getAccessToken(), "old-access");
  assert.equal(store.getWorkspaceId(), "old-workspace");
});

test("registration survives an old workspace switch and reports session setup failures after creation", async () => {
  const store = new MemorySessionStore({ accessToken: "old", workspaceId: "first" });
  const registrationResponse = Promise.withResolvers<Response>();
  let profileAvailable = true;
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input) => {
      const path = new URL(String(input)).pathname;
      if (path === "/auth/register") return registrationResponse.promise.then((resp) => resp.clone());
      if (path === "/auth/workspace") return Response.json({ id: "second" });
      return profileAvailable
        ? Response.json({ workspaces: [{ id: "personal" }] })
        : Response.json({}, { status: 503 });
    },
  });
  const registering = client.register("person@example.com", "test-password");
  await client.selectWorkspace("second");
  registrationResponse.resolve(Response.json({
    access_token: "registered", refresh_token: "registered-refresh",
  }, { status: 201 }));
  await registering;
  assert.equal(store.getWorkspaceId(), "personal");
  assert.equal(store.getAccessToken(), "registered");
  profileAvailable = false;
  await assert.rejects(client.register("another@example.com", "test-password"), {
    code: "registration_login_required",
    status: 201,
  });
  assert.equal(store.getAccessToken(), "registered");
});

test("login retains a valid preference and clears it for a user with zero workspaces", async () => {
  const store = new MemorySessionStore({ workspaceId: "preferred" });
  let workspaces = [{ id: "first" }, { id: "preferred" }];
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input) => new URL(String(input)).pathname === "/auth/token"
      ? Response.json({ access_token: "access", refresh_token: "refresh" })
      : Response.json({ workspaces }),
  });
  await client.login("member@example.com", "test-password");
  assert.equal(store.getWorkspaceId(), "preferred");
  workspaces = [];
  await client.login("empty@example.com", "test-password");
  assert.equal(store.getWorkspaceId(), null);
});

test("changePassword distinguishes old-password failure from session expiry and accepts 204", async () => {
  const store = new MemorySessionStore({
    accessToken: "access", refreshToken: "refresh", workspaceId: "workspace",
  });
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input, init) => {
      assert.equal(new URL(String(input)).pathname, "/auth/change-password");
      const headers = new Headers(init?.headers);
      assert.equal(headers.get("Authorization"), "Bearer access");
      assert.equal(headers.get("X-Workspace-Id"), "workspace");
      const body = JSON.parse(String(init?.body));
      assert.equal(body.new_password, "new-test-password");
      return body.old_password === "correct"
        ? new Response(null, { status: 204 })
        : Response.json({ error: { code: "invalid_current_password", message: "wrong" } }, { status: 400 });
    },
  });
  await assert.rejects(client.changePassword("wrong", "new-test-password"), { code: "invalid_current_password" });
  await client.changePassword("correct", "new-test-password");
  assert.equal(store.getAccessToken(), "access");
});

test("changePassword rotates tokens on 200 response and blocks stale write after session switch", async (t) => {
  simulateBrowser(t);
  const store = new BrowserSessionStore();
  const initial = store.startSession("old-access", "old-refresh", "ws-1", null);
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input, init) => {
      const path = new URL(String(input)).pathname;
      if (path === "/auth/change-password") {
        assert.equal(new Headers(init?.headers).get("Authorization"), "Bearer old-access");
        return Response.json({
          access_token: "rotated-after-pw",
          refresh_token: "rotated-refresh-after-pw",
          token_type: "bearer",
        });
      }
      assert.equal(path, "/accounts");
      assert.equal(new Headers(init?.headers).get("Authorization"), "Bearer rotated-after-pw");
      return Response.json([]);
    },
  });

  await client.changePassword("old-pass", "NewPassword123!");
  assert.equal(store.getAccessToken(), "rotated-after-pw");
  assert.equal(store.getRefreshToken(), "rotated-refresh-after-pw");
  assert.equal(store.snapshot().sessionId, initial.sessionId);
  assert.deepEqual(await client.listAccounts(), []);
});

test("switch validates membership, cancels the old stream and rejects an old response body", { timeout: 2000 }, async () => {
  const store = new MemorySessionStore({
    accessToken: "access", refreshToken: "refresh", workspaceId: "first",
  });
  const decoding = Promise.withResolvers<void>();
  const finishReading = Promise.withResolvers<void>();
  const opened = Promise.withResolvers<void>();
  let selectionChanges = 0;
  let streamCancels = 0;
  const client = createApiClient({
    sessionStore: store,
    onWorkspaceChanged: () => { selectionChanges += 1; },
    fetchImpl: async (input, init) => {
      const path = new URL(String(input)).pathname;
      const workspace = new Headers(init?.headers).get("X-Workspace-Id");
      if (path === "/auth/workspace") {
        return workspace === "second"
          ? Response.json({ id: workspace })
          : Response.json({ error: { code: "workspace_access_denied", message: "forbidden" } }, { status: 403 });
      }
      if (path === "/events/stream") {
        assert.equal(workspace, "first");
        return new Response(new ReadableStream({
          cancel() { streamCancels += 1; },
        }), { headers: { "Content-Type": "text/event-stream" } });
      }
      assert.equal(path, "/accounts");
      if (workspace === "second") return Response.json([{ id: "in-second" }]);
      assert.equal(workspace, "first");
      const response = new Response("[]");
      response.json = async () => {
        decoding.resolve();
        await finishReading.promise;
        return [{ id: "in-first" }];
      };
      return response;
    },
  });
  const subscription = client.subscribeWorkspaceEvents({
    signal: new AbortController().signal,
    onOpen: opened.resolve,
    onEvent: () => assert.fail("unexpected event"),
  });
  const oldActivity = client.workspaceActivity();
  await opened.promise;
  const oldAccounts = client.listAccounts();
  await decoding.promise;

  await assert.rejects(client.selectWorkspace("foreign"), { code: "workspace_access_denied" });
  assert.equal(store.getWorkspaceId(), "first");
  assert.equal(streamCancels, 0);
  await client.selectWorkspace("second");
  await subscription;
  assert.equal(selectionChanges, 1);
  assert.equal(streamCancels, 1);
  assert.equal(oldActivity.signal.aborted, true);
  assert.equal(oldActivity.isCurrent(), false);
  finishReading.resolve();
  await assert.rejects(oldAccounts, { name: "AbortError" });
  assert.equal((await client.listAccounts())[0].id, "in-second");
});

test("an old in-flight 401 never retries in the newly selected workspace", async () => {
  const store = new MemorySessionStore({ accessToken: "access", workspaceId: "first" });
  const oldResponse = Promise.withResolvers<Response>();
  const requests: string[] = [];
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input) => {
      const path = new URL(String(input)).pathname;
      requests.push(path);
      return path === "/auth/workspace" ? Response.json({ id: "second" }) : oldResponse.promise;
    },
  });
  const oldAction = client.triggerAllSync();
  await client.selectWorkspace("second");
  oldResponse.resolve(Response.json({}, { status: 401 }));
  await assert.rejects(oldAction, { name: "AbortError" });
  assert.deepEqual(requests, ["/sync/trigger-all", "/auth/workspace"]);
});

test("a late attachment body cannot start a download in the new workspace", async () => {
  const store = new MemorySessionStore({ accessToken: "access", workspaceId: "first" });
  const bodyStarted = Promise.withResolvers<void>();
  const body = Promise.withResolvers<Blob>();
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input) => {
      if (new URL(String(input)).pathname === "/auth/workspace") {
        return Response.json({ id: "second" });
      }
      const response = new Response();
      response.blob = () => {
        bodyStarted.resolve();
        return body.promise;
      };
      return response;
    },
  });
  const download = client.downloadAttachment("mail", "attachment", "sample.txt");
  await bodyStarted.promise;
  await client.selectWorkspace("second");
  body.resolve(new Blob(["old content"]));
  await assert.rejects(download, { name: "AbortError" });
});

test("existing browser sessions remain usable and are migrated on sign-in", async (t) => {
  const values = new Map([
    ["mailos_access_token", "legacy-access"],
    ["mailos_refresh_token", "legacy-refresh"],
    ["mailos_workspace_id", "shared-workspace"],
  ]);
  const { browser, getReloads } = simulateBrowser(t, values);
  const store = new BrowserSessionStore();
  assert.equal(store.getAccessToken(), "legacy-access");
  assert.equal(store.getWorkspaceId(), "shared-workspace");
  const calls: Array<string | null> = [];
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (_input, init) => {
      calls.push(new Headers(init?.headers).get("Authorization"));
      return Response.json([]);
    },
  });
  const stop = client.watchBrowserSession();
  try {
    const otherTab = new BrowserSessionStore();
    otherTab.setTokens("rotated-access", "rotated-refresh");
    browser.dispatchEvent(new Event("storage"));
    await client.listAccounts();
    assert.deepEqual(calls, ["Bearer rotated-access"]);
    assert.equal(getReloads(), 0);

    otherTab.startSession("different-user", "different-refresh", "shared-workspace", otherTab.snapshot().sessionId);
    assert.equal(values.has("mailos_access_token"), false);
    await assert.rejects(client.triggerAllSync(), { name: "AbortError" });
    assert.equal(calls.length, 1);
    browser.dispatchEvent(new Event("storage"));
    browser.dispatchEvent(new Event("storage"));
    assert.equal(getReloads(), 1);
  } finally {
    stop();
  }
});

test("a refresh writing at the same time as a different login cannot mix their tokens", async (t) => {
  const { browser } = simulateBrowser(t);
  const store = new BrowserSessionStore();
  const old = store.startSession("old-access", "old-refresh", "shared-workspace", null);
  const otherTab = new BrowserSessionStore();
  const originalWrite = browser.localStorage.setItem;
  let interleaved = false;
  browser.localStorage.setItem = (key, value) => {
    if (key === `mailos_tokens:${old.sessionId}` && !interleaved) {
      interleaved = true;
      otherTab.startSession("new-access", "new-refresh", "shared-workspace", old.sessionId);
    }
    originalWrite(key, value);
  };
  const client = createApiClient({
    sessionStore: store,
    fetchImpl: async (input) => new URL(String(input)).pathname === "/auth/refresh"
      ? Response.json({ access_token: "late-access", refresh_token: "late-refresh" })
      : Response.json({}, { status: 401 }),
  });
  await assert.rejects(client.listAccounts(), { name: "AbortError" });
  assert.equal(interleaved, true);
  assert.equal(otherTab.getAccessToken(), "new-access");
  assert.equal(otherTab.getRefreshToken(), "new-refresh");
  assert.equal(browser.localStorage.getItem(`mailos_tokens:${old.sessionId}`), null);
});

test("rotation after logout cannot reactivate the ended browser session", (t) => {
  simulateBrowser(t);
  const store = new BrowserSessionStore();
  const { sessionId } = store.startSession("old", "refresh", "personal", null);
  assert.ok(sessionId);
  store.endSession(sessionId);
  store.rotateTokens(sessionId, "late-access", "late-refresh");
  assert.equal(store.getAccessToken(), null);
  assert.equal(store.getWorkspaceId(), null);
});
