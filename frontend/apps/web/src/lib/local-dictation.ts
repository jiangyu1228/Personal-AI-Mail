export type DictationLanguage = "zh-CN" | "en-US";
export interface DictationState {phase: string; message: string; interim: string}
export interface SpeechResultEvent {resultIndex: number; results: ArrayLike<ArrayLike<{transcript: string} | undefined> & {isFinal: boolean}>}
interface Engine {
  lang: string; continuous: boolean; interimResults: boolean; processLocally: boolean;
  onstart: (() => void) | null; onend: (() => void) | null; onnomatch: (() => void) | null;
  onerror: ((event: {error: string}) => void) | null; onresult: ((event: SpeechResultEvent) => void) | null;
  start(): void; stop(): void; abort(): void;
}
type Options = {langs: string[]; processLocally: boolean; quality: string};
interface Recognition {new(): Engine; available?(options: Options): Promise<string>; install?(options: Options): Promise<boolean>}
export interface LocalSpeechHost {isSecureContext?: boolean; SpeechRecognition?: Recognition; webkitSpeechRecognition?: Recognition}

/** 每次启动独立检查设备端能力，通过代次使取消后的异步结果失效。 */
export function createLocalDictation(host: LocalSpeechHost, language: DictationLanguage, notify: (state: DictationState) => void, commit: (text: string) => void) {
  const api = host.SpeechRecognition ?? host.webkitSpeechRecognition;
  const options = {langs: [language], processLocally: true, quality: "dictation"};
  let epoch = 0;
  let engine: Engine | null = null;
  let phase = "ready";
  function update(next: string, message: string, interim = "") {
    phase = next;
    notify({phase, message, interim});
  }
  function finish(next: string, message: string) {
    epoch++;
    engine = null;
    update(next, message);
  }
  return {
    async start() {
      if (engine || phase === "checking" || phase === "installing") return;
      const ticket = ++epoch;
      update("checking", "正在检查设备端语言包");
      try {
        if (host.isSecureContext === false || !api?.available) return finish("error", "当前环境不支持安全设备端听写");
        const status = await api.available(options);
        if (ticket !== epoch) return;
        if (status === "downloadable") return update(status, "需要安装此语言的设备端语言包");
        if (status === "downloading") return update(status, "语言包下载中，稍后重试");
        if (status !== "available") return finish("error", "设备端语言不可用");
        engine = new api();
        if (!("processLocally" in engine)) return finish("error", "浏览器不支持设备端听写");
        engine.processLocally = true;
        if (!engine.processLocally) return finish("error", "无法启用设备端听写");
        engine.lang = language;
        engine.continuous = engine.interimResults = true;
        const finals = new Set<number>();
        engine.onstart = () => { if (ticket === epoch && phase !== "stopping") update("listening", "正在听写"); };
        engine.onresult = event => {
          if (ticket !== epoch) return;
          let interim = "";
          for (let index = 0; index < event.results.length; index++) {
            const part = event.results[index];
            const text = part[0]?.transcript ?? "";
            if (!part.isFinal) interim += text;
            else if (!finals.has(index) && text.trim()) { finals.add(index); commit(text); }
          }
          update(phase, phase === "stopping" ? "正在结束听写" : "正在听写", interim);
        };
        engine.onnomatch = () => { if (ticket === epoch) update(phase, "未识别到语音"); };
        engine.onend = () => { if (ticket === epoch) finish("ended", finals.size ? "听写已结束" : "未识别到声音"); };
        engine.onerror = ({error}) => {
          const messages: Record<string,string> = {"not-allowed":"请允许麦克风权限", "audio-capture":"未找到可用麦克风", "language-not-supported":"语言不可用", "no-speech":"未听到声音"};
          if (ticket === epoch) finish("error", messages[error] ?? "设备端听写失败，可继续键入");
        };
        engine.start();
      } catch { if (ticket === epoch) finish("error", "设备端识别不可用，请检查权限或浏览器策略"); }
    },
    async install() {
      if (phase !== "downloadable") return;
      const ticket = ++epoch;
      update("installing", "正在安装语言包");
      try {
        const installed = await api?.install?.(options);
        if (ticket === epoch) finish(installed ? "ready" : "error", installed ? "可以开始听写" : "语言包安装失败");
      } catch { if (ticket === epoch) finish("error", "语言包安装失败"); }
    },
    stop() { if (engine && phase !== "stopping") { update("stopping", "正在结束听写"); engine.stop(); } },
    cancel() { const previous = engine; finish("ready", ""); previous?.abort(); },
  };
}

/** 按当前选区提交最终片段，仅在宿主同步接受更新时移动光标。 */
export function insertDictationText(field: Pick<HTMLInputElement, "value" | "selectionStart" | "selectionEnd" | "setSelectionRange">, text: string, commit: (next: string) => void) {
  if (!text.trim()) return;
  const start = field.selectionStart ?? field.value.length;
  const next = field.value.slice(0, start) + text + field.value.slice(field.selectionEnd ?? start);
  commit(next);
  if (field.value === next && field.selectionStart !== null) field.setSelectionRange(start + text.length, start + text.length);
}
