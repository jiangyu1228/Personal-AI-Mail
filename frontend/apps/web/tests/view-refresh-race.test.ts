import assert from "node:assert/strict";
import test from "node:test";

import {
  buildMailViewSignature,
  isViewUnchanged,
  LatestRequestGate,
  pruneSelectedIds,
  type MailViewSignatureParams,
} from "../src/lib/format.ts";

function createViewParams(
  overrides: Partial<MailViewSignatureParams> = {}
): MailViewSignatureParams {
  return {
    accountId: "",
    quickFilter: "all",
    aiFilter: "all",
    appliedQuery: "",
    sender: "",
    hasAttachment: "any",
    dateFrom: "",
    dateTo: "",
    searchScope: "all",
    sortBy: "received_at_desc",
    page: 1,
    ...overrides,
  };
}

test("buildMailViewSignature produces deterministic collision-free signatures across filter changes", () => {
  const inbox = buildMailViewSignature(createViewParams({ quickFilter: "all" }));
  const inboxSame = buildMailViewSignature(
    createViewParams({ quickFilter: "all", sender: "   " })
  );
  const trash = buildMailViewSignature(createViewParams({ quickFilter: "trash" }));
  const aiWork = buildMailViewSignature(createViewParams({ aiFilter: "工作" }));
  const page2 = buildMailViewSignature(createViewParams({ page: 2 }));

  assert.equal(inbox, inboxSame);
  assert.notEqual(inbox, trash);
  assert.notEqual(inbox, aiWork);
  assert.notEqual(inbox, page2);

  // 分隔符冲突防护：不同字段中包含 "|" 或 ":" 不应碰撞
  const sigA = buildMailViewSignature(
    createViewParams({ appliedQuery: "a|b", sender: "c" })
  );
  const sigB = buildMailViewSignature(
    createViewParams({ appliedQuery: "a", sender: "b|c" })
  );
  assert.notEqual(sigA, sigB);
});

test("isViewUnchanged and LatestRequestGate.isLatestForView guard ticket and view ownership", () => {
  const sigInbox = buildMailViewSignature(createViewParams({ quickFilter: "all" }));
  const sigTrash = buildMailViewSignature(createViewParams({ quickFilter: "trash" }));

  assert.equal(isViewUnchanged(sigInbox, sigInbox), true);
  assert.equal(isViewUnchanged(sigInbox, sigTrash), false);

  const gate = new LatestRequestGate();
  const ticket1 = gate.next();
  assert.equal(gate.isLatestForView(ticket1, sigInbox, sigInbox), true);
  // 视图已切换但新视图尚未发出请求时，旧视图响应也必须被拒绝
  assert.equal(gate.isLatestForView(ticket1, sigInbox, sigTrash), false);

  const ticket2 = gate.next();
  // 同视图重刷时旧序号响应必须被拒绝
  assert.equal(gate.isLatestForView(ticket1, sigInbox, sigInbox), false);
  assert.equal(gate.isLatestForView(ticket2, sigTrash, sigTrash), true);
});

test("相同词和时间排序切换到语义模式时，关键词视图的迟到响应被丢弃", () => {
  const params = createViewParams({ appliedQuery: "邀请" });
  const keyword = buildMailViewSignature(params);
  const semantic = buildMailViewSignature({ ...params, searchMode: "semantic" });
  const gate = new LatestRequestGate();
  assert.equal(buildMailViewSignature({ ...params, searchMode: "keyword" }), keyword);
  assert.equal(gate.isLatestForView(gate.next(), keyword, semantic), false);
});

test("pruneSelectedIds retains only selections still visible in latest list", () => {
  assert.deepEqual(pruneSelectedIds([], ["m-1", "m-2"]), []);
  assert.deepEqual(
    pruneSelectedIds(["t-1", "t-2"], ["t-1", "t-3", "t-4"]),
    ["t-1"]
  );
  assert.deepEqual(
    pruneSelectedIds(["t-1", "t-2"], new Set(["t-1", "t-2", "t-3"])),
    ["t-1", "t-2"]
  );
});

test("delayed batch callback after switching Inbox -> Trash refreshes Trash without overwriting view or wiping Trash selections", async () => {
  const gate = new LatestRequestGate();

  let currentParams = createViewParams({ quickFilter: "all" });
  let currentSignature = buildMailViewSignature(currentParams);
  let messages: Array<{ id: string; view: string }> = [
    { id: "inbox-1", view: "all" },
    { id: "inbox-2", view: "all" },
  ];
  let selectedIds: string[] = ["inbox-1"];
  const fetchLog: string[] = [];

  const switchView = (next: Partial<MailViewSignatureParams>) => {
    currentParams = createViewParams({ ...currentParams, ...next });
    currentSignature = buildMailViewSignature(currentParams);
    // 切换视图立即清空勾选
    selectedIds = [];
  };

  let resolveStaleInboxLoad!: (items: Array<{ id: string; view: string }>) => void;
  let resolveBatchAction!: () => void;

  const startListLoad = (
    overridePromise?: Promise<Array<{ id: string; view: string }>>
  ) => {
    const expectedSignature = currentSignature;
    const capturedQuickFilter = currentParams.quickFilter;
    const ticket = gate.next();
    fetchLog.push(capturedQuickFilter);

    const request =
      overridePromise ??
      Promise.resolve(
        capturedQuickFilter === "trash"
          ? [
              { id: "trash-1", view: "trash" },
              { id: "trash-2", view: "trash" },
              { id: "inbox-1", view: "trash" },
            ]
          : [{ id: "inbox-2", view: "all" }]
      );

    return request.then((items) => {
      if (gate.isLatestForView(ticket, expectedSignature, currentSignature)) {
        messages = items;
        selectedIds = pruneSelectedIds(
          selectedIds,
          items.map((m) => m.id)
        );
      }
    });
  };

  // 1. 视图 A（收件箱）存在一个慢速列表刷新请求，同时发起延迟批量移入回收站操作
  const staleInboxLoad = startListLoad(
    new Promise((resolve) => {
      resolveStaleInboxLoad = resolve;
    })
  );
  const startedSignature = currentSignature;
  const batchPromise = new Promise<void>((resolve) => {
    resolveBatchAction = resolve;
  }).then(() => {
    if (isViewUnchanged(startedSignature, currentSignature)) {
      selectedIds = [];
    }
    // 不调用旧闭包 loadMessages，而是按当前视图触发最新刷新
    return startListLoad();
  });

  // 2. 批量响应返回前，用户切换到视图 B（回收站），加载完成并勾选了 trash-1
  switchView({ quickFilter: "trash" });
  await startListLoad(
    Promise.resolve([
      { id: "trash-1", view: "trash" },
      { id: "trash-2", view: "trash" },
    ])
  );
  selectedIds = ["trash-1"];

  // 3. 视图 A 的旧列表响应迟到返回：应被完全丢弃
  resolveStaleInboxLoad([{ id: "stale-inbox-only", view: "all" }]);
  await staleInboxLoad;
  assert.deepEqual(
    messages.map((m) => m.id),
    ["trash-1", "trash-2"]
  );
  assert.deepEqual(selectedIds, ["trash-1"]);

  // 4. 视图 A 的批量操作迟到返回：仅触发按视图 B（回收站）参数刷新，且不误清空用户在回收站勾选的 trash-1
  resolveBatchAction();
  await batchPromise;
  assert.deepEqual(fetchLog, ["all", "trash", "trash"]);
  assert.deepEqual(
    messages.map((m) => m.id),
    ["trash-1", "trash-2", "inbox-1"]
  );
  assert.deepEqual(selectedIds, ["trash-1"]);
});

test("same-view batch completion clears selection and reloads current view", async () => {
  const gate = new LatestRequestGate();
  const currentParams = createViewParams({ quickFilter: "all" });
  const currentSignature = buildMailViewSignature(currentParams);
  let selectedIds = ["inbox-1", "inbox-2"];
  let messages = [
    { id: "inbox-1", view: "all" },
    { id: "inbox-2", view: "all" },
    { id: "inbox-3", view: "all" },
  ];

  const startedSignature = currentSignature;
  await Promise.resolve();
  if (isViewUnchanged(startedSignature, currentSignature)) {
    selectedIds = [];
  }
  const ticket = gate.next();
  const refreshed = [{ id: "inbox-3", view: "all" }];
  if (gate.isLatestForView(ticket, currentSignature, currentSignature)) {
    messages = refreshed;
    selectedIds = pruneSelectedIds(
      selectedIds,
      refreshed.map((m) => m.id)
    );
  }

  assert.deepEqual(selectedIds, []);
  assert.deepEqual(
    messages.map((m) => m.id),
    ["inbox-3"]
  );
});

test("handleReanalyze reads latest aiFilter ref and triggers latest-view refresh only when filtered", async () => {
  const refreshedViews: string[] = [];
  let aiFilter: "all" | "工作" | "账单" = "工作";
  const requestLatestListRefresh = () => {
    refreshedViews.push(
      buildMailViewSignature(createViewParams({ aiFilter }))
    );
  };

  // 场景 1：在「工作」分类发起重分析，返回前已切回「全部」，不应触发旧分类刷新
  let resolveFirst!: () => void;
  const firstReanalyze = new Promise<void>((resolve) => {
    resolveFirst = resolve;
  }).then(() => {
    if (aiFilter !== "all") {
      requestLatestListRefresh();
    }
  });
  aiFilter = "all";
  resolveFirst();
  await firstReanalyze;
  assert.deepEqual(refreshedViews, []);

  // 场景 2：在「全部」发起重分析，返回前切换到「账单」分类，应按「账单」视图刷新
  let resolveSecond!: () => void;
  const secondReanalyze = new Promise<void>((resolve) => {
    resolveSecond = resolve;
  }).then(() => {
    if (aiFilter !== "all") {
      requestLatestListRefresh();
    }
  });
  aiFilter = "账单";
  resolveSecond();
  await secondReanalyze;
  assert.deepEqual(refreshedViews, [
    buildMailViewSignature(createViewParams({ aiFilter: "账单" })),
  ]);
});
