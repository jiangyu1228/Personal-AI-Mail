import assert from "node:assert/strict";
import test from "node:test";

import {
  createLocalDictation,
  insertDictationText,
  type DictationLanguage,
  type DictationState,
  type LocalSpeechHost,
  type SpeechResultEvent,
} from "../src/lib/local-dictation.ts";

type Options = { langs: string[]; processLocally: boolean; quality: string };
type Availability = "available" | "unavailable" | "downloadable" | "downloading";

/** 构造浏览器累积返回的结果列表，保留空候选、临时结果与重复索引。 */
function result(resultIndex: number, ...parts: [string | null, boolean][]): SpeechResultEvent {
  return {
    resultIndex,
    results: parts.map(([transcript, isFinal]) => ({
      isFinal,
      length: transcript === null ? 0 : 1,
      ...(transcript === null ? {} : { 0: { transcript } }),
    })),
  };
}

/** 只替换浏览器识别器，检查、安装、启动与异步回调均可独立驱动。 */
function speechApi() {
  const checks: Options[] = [];
  const installs: Options[] = [];
  const engines: Engine[] = [];
  const status = new Map<string, Availability>([["zh-CN", "available"], ["en-US", "available"]]);
  class Engine {
    lang = "";
    continuous = false;
    interimResults = false;
    processLocally = false;
    starts = 0;
    stops = 0;
    aborts = 0;
    onstart: (() => void) | null = null;
    onend: (() => void) | null = null;
    onerror: ((event: { error: string }) => void) | null = null;
    onresult: ((event: SpeechResultEvent) => void) | null = null;
    onnomatch: (() => void) | null = null;

    constructor() { engines.push(this); }
    static async available(options: Options) {
      checks.push(options);
      return status.get(options.langs[0]) ?? "unavailable";
    }
    static async install(options: Options) {
      installs.push(options);
      status.set(options.langs[0], "available");
      return true;
    }
    start() { this.starts++; }
    stop() { this.stops++; }
    abort() { this.aborts++; }
  }
  return { Engine, engines, checks, installs, status };
}

/** 观察与组件相同的状态通知和最终文本回调。 */
function control(host: LocalSpeechHost, language: DictationLanguage = "zh-CN") {
  const states: DictationState[] = [];
  const finals: string[] = [];
  const session = createLocalDictation(host, language, (state) => states.push(state), (text) => finals.push(text));
  return { session, states, finals, state: () => states.at(-1)! };
}

test("首次和重试都按当前语言检查设备端听写，英文与中文的安装状态相互独立", async () => {
  const api = speechApi();
  api.status.set("en-US", "downloadable");
  const host = { SpeechRecognition: api.Engine };
  const chinese = control(host);
  const english = control(host, "en-US");
  assert.deepEqual([api.checks.length, api.installs.length, api.engines.length], [0, 0, 0]);
  await chinese.session.start();
  const [engine] = api.engines;
  assert.deepEqual(
    [engine.lang, engine.processLocally, engine.continuous, engine.interimResults, engine.starts],
    ["zh-CN", true, true, true, 1]
  );
  engine.onstart!();
  assert.equal(chinese.state().phase, "listening");
  chinese.session.cancel();
  await english.session.start();
  assert.equal(english.state().phase, "downloadable");
  assert.equal(api.installs.length, 0);
  assert.equal(api.engines.reduce((total, item) => total + item.starts, 0), 1);
  await english.session.install();
  const options = { langs: ["en-US"], processLocally: true, quality: "dictation" };
  assert.deepEqual(api.installs, [options]);
  assert.equal(english.state().phase, "ready");
  assert.equal(api.engines.reduce((total, item) => total + item.starts, 0), 1);
  await english.session.start();
  assert.deepEqual(api.checks, [{ ...options, langs: ["zh-CN"] }, options, options]);
  assert.equal(api.engines.at(-1)?.lang, "en-US");
  assert.equal(api.engines.at(-1)?.processLocally, true);
});

test("仅有旧识别器、未提供本地属性或忽略该属性时均不能启动麦克风", async () => {
  const api = speechApi();
  class MissingLocal extends api.Engine {
    constructor() { super(); Reflect.deleteProperty(this, "processLocally"); }
  }
  class IgnoresLocal extends api.Engine {
    constructor() {
      super();
      Object.defineProperty(this, "processLocally", { get: () => false, set: () => {} });
    }
  }
  class Legacy extends api.Engine {}
  Object.defineProperty(Legacy, "available", { value: undefined });
  for (const host of [
    {}, { webkitSpeechRecognition: Legacy }, { SpeechRecognition: MissingLocal },
    { SpeechRecognition: IgnoresLocal }, { isSecureContext: false, SpeechRecognition: api.Engine },
  ]) {
    const { session, state } = control(host);
    await session.start();
    assert.equal(state().phase, "error");
    assert.match(state().message, /设备端|安全|HTTPS/);
  }
  assert.equal(api.engines.some((engine) => engine.starts > 0), false);
  assert.deepEqual(api.installs, []);
});

test("下载中、不可用、策略拒绝与安装失败结束等待并保留文字", async () => {
  const api = speechApi();
  const { session, state, finals } = control({ SpeechRecognition: api.Engine });
  api.status.set("zh-CN", "downloading");
  await session.start();
  assert.equal(state().phase, "downloading");
  api.status.set("zh-CN", "unavailable");
  await session.start();
  assert.match(state().message, /不支持|不可用/);
  api.status.set("zh-CN", "downloadable");
  await session.start();
  api.Engine.install = async () => false;
  await session.install();
  assert.match(state().message, /安装/);
  api.Engine.available = async () => { throw new DOMException("", "NotAllowedError"); };
  await session.start();
  assert.match(state().message, /权限|允许|策略/);
  assert.deepEqual(finals, []);
  assert.equal(api.engines.some((engine) => engine.starts > 0), false);
});

test("重复最终结果按索引去重，不同索引相同文本仍保留；未变的预览保留，可整段撤回", async () => {
  const api = speechApi();
  const { session, state, finals } = control({ SpeechRecognition: api.Engine }, "en-US");
  await session.start();
  const engine = api.engines[0];
  engine.onstart!();
  const emit = engine.onresult!;
  emit(result(0, ["Go", false], [" n", false]));
  assert.equal(state().interim, "Go n");
  emit(result(1, ["Go", false], [" now", false]));
  assert.equal(state().interim, "Go now");
  assert.deepEqual(finals, []);
  emit(result(0, ["Go", true], [" now", false]));
  emit(result(0, ["Go", true], [" now", false]));
  assert.deepEqual(finals, ["Go"]);
  emit(result(1, ["Go", true]));
  assert.equal(state().interim, "");
  emit(result(1, ["Go", true], [" now", true], [" now", true]));
  assert.equal(finals.join(""), "Go now now");
  assert.equal(state().interim, "");
});

test("停止只调用一次 stop，接收结束前最后一段；自然结束使旧结果与错误失效", async () => {
  const api = speechApi();
  const { session, state, finals } = control({ SpeechRecognition: api.Engine });
  await session.start();
  const engine = api.engines[0];
  const lateResult = engine.onresult!;
  const lateStart = engine.onstart!;
  const lateError = engine.onerror!;
  session.stop();
  session.stop();
  lateStart();
  assert.equal(state().phase, "stopping");
  assert.deepEqual([engine.stops, engine.aborts], [1, 0]);
  lateResult(result(0, ["报价", true], ["待定", false]));
  engine.onend!();
  lateResult(result(1, ["报价", true], ["错误", true]));
  lateError({ error: "network" });
  assert.equal(state().phase, "ended");
  assert.equal(state().interim, "");
  assert.deepEqual(finals, ["报价"]);
});

test("取消保留已定稿文字，丢弃预览和旧会话排队回调；下一次可重用索引零", async () => {
  const api = speechApi();
  const { session, state, finals } = control({ SpeechRecognition: api.Engine });
  await session.start();
  const old = api.engines[0];
  const oldResult = old.onresult!;
  const oldEnd = old.onend!;
  oldResult(result(0, ["甲", true], ["草稿", false]));
  session.cancel();
  assert.equal(old.aborts, 1);
  assert.equal(state().interim, "");
  await session.start();
  const next = api.engines.at(-1)!;
  next.onstart!();
  oldResult(result(1, ["甲", true], ["旧", true]));
  oldEnd();
  assert.equal(state().phase, "listening");
  next.onresult!(result(0, ["乙", true]));
  assert.deepEqual(finals, ["甲", "乙"]);
});

test("双击开始、取消未完成的检查与安装，迟到成功无法启动或覆盖新状态", async () => {
  const api = speechApi();
  const { session, states, state } = control({ SpeechRecognition: api.Engine });
  const check = Promise.withResolvers<Availability>();
  api.Engine.available = () => check.promise;
  const checking = session.start();
  const duplicate = session.start();
  session.cancel();
  api.Engine.available = async () => "downloadable";
  await session.start();
  check.resolve("available");
  await Promise.all([checking, duplicate]);
  assert.equal(state().phase, "downloadable");
  const download = Promise.withResolvers<boolean>();
  api.Engine.install = () => download.promise;
  const installing = session.install();
  session.cancel();
  const afterCancel = states.length;
  download.resolve(true);
  await installing;
  assert.equal(states.length, afterCancel);
  assert.equal(api.engines.some((engine) => engine.starts > 0), false);
});

test("拒绝麦克风、无采集设备及语言不可用给出各自原因，晚到 end 不抹掉错误", async () => {
  const api = speechApi();
  const { session, state, finals } = control({ SpeechRecognition: api.Engine });
  for (const [code, reason] of [
    ["not-allowed", /权限|允许/], ["audio-capture", /麦克风/],
    ["language-not-supported", /语言/], ["no-speech", /声音|语音/],
  ] as const) {
    await session.start();
    const engine = api.engines.at(-1)!;
    const end = engine.onend!;
    const emit = engine.onresult!;
    engine.onerror!({ error: code });
    end();
    emit(result(0, ["不应写入", true]));
    assert.equal(state().phase, "error");
    assert.match(state().message, reason);
  }
  assert.deepEqual(finals, []);
});

test("空结果、零候选、空白最终、nomatch 和自然结束均不替换选区", async () => {
  const api = speechApi();
  const { session, state, finals } = control({ SpeechRecognition: api.Engine });
  await session.start();
  const engine = api.engines[0];
  engine.onresult!(result(0));
  engine.onresult!(result(0, [null, true], [" \t", true], ["临时", false]));
  engine.onnomatch!();
  assert.equal(state().interim, "");
  engine.onend!();
  assert.match(state().message, /没有|未识别|未听/);
  assert.deepEqual(finals, []);
});

test("在实时选区插入并推进光标；后续手改文字、光标后的内容和引擎给出的空格均保留", () => {
  const field = {
    value: "Dear Alex,\nold\nRegards", selectionStart: 11, selectionEnd: 14,
    setSelectionRange(start: number, end: number) {
      this.selectionStart = start;
      this.selectionEnd = end;
    },
  };
  const commit = (next: string) => { field.value = next; };
  insertDictationText(field, "Quote", commit);
  assert.deepEqual([field.value, field.selectionStart, field.selectionEnd], ["Dear Alex,\nQuote\nRegards", 16, 16]);
  field.value = "Dear Alex,\nQuote 42!\nRegards";
  field.setSelectionRange(19, 19);
  insertDictationText(field, " Friday", commit);
  assert.deepEqual([field.value, field.selectionStart, field.selectionEnd], ["Dear Alex,\nQuote 42 Friday!\nRegards", 26, 26]);
  field.setSelectionRange(0, 4);
  insertDictationText(field, " \n", () => assert.fail("空产物覆盖选区"));
  assert.deepEqual([field.selectionStart, field.selectionEnd], [0, 4]);
});

test("不能设置选区的输入追加在末尾；宿主拒绝写入时不动光标", () => {
  const field = {
    value: "Original", selectionStart: null, selectionEnd: null,
    setSelectionRange() { assert.fail("不支持选区"); },
  };
  insertDictationText(field, " input", (next) => { field.value = next; });
  assert.equal(field.value, "Original input");
  const selected = { ...field, selectionStart: 0, selectionEnd: 3 };
  insertDictationText(selected, "changed", () => {});
  assert.equal(selected.value, "Original input");
});
