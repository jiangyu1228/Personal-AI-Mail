"use client";

import { useEffect, useRef, useState, type RefObject } from "react";
import { flushSync } from "react-dom";
import { ChevronDown, Languages, Mic, Square } from "lucide-react";
import { createLocalDictation, insertDictationText, type DictationLanguage, type DictationState, type LocalSpeechHost } from "@/lib/local-dictation";

/** 语言包安装和麦克风启动均由用户触发，卸载时取消旧回调。 */
export function DictationControl({targetRef, onChange, disabled, compact = false}: {targetRef: RefObject<HTMLInputElement | HTMLTextAreaElement | null>; value: string; onChange: (text: string) => void; disabled?: boolean; compact?: boolean}) {
  const [language, setLanguage] = useState<DictationLanguage>("zh-CN");
  const [state, setState] = useState<DictationState>({phase:"ready", message:"", interim:""});
  const change = useRef(onChange);
  change.current = onChange;
  const session = useRef<ReturnType<typeof createLocalDictation> | null>(null);
  useEffect(() => {
    let active = true;
    setState({phase:"ready", message:"", interim:""});
    const current = createLocalDictation(window as LocalSpeechHost, language, next => { if (active) setState(next); }, text => {
      const field = targetRef.current;
      if (active && field && !disabled) insertDictationText(field, text, next => flushSync(() => change.current(next)));
    });
    session.current = current;
    return () => { active = false; current.cancel(); };
  }, [language, targetRef, disabled]);
  const listening = state.phase === "listening" || state.phase === "stopping";
  const downloadable = state.phase === "downloadable";
  const actionLabel = listening ? "停止听写" : downloadable ? "安装语言包" : "开始听写";
  const status = state.interim || state.message;
  const Icon = listening ? Square : Mic;
  const controls = (
    <select aria-label="听写语言" value={language} onChange={event => setLanguage(event.target.value as DictationLanguage)}
      className={compact ? "h-8 appearance-none rounded-lg bg-transparent pl-7 pr-6 text-foreground outline-offset-2 focus-visible:outline-primary" : undefined}>
      <option className={compact ? "bg-card" : undefined} value="zh-CN">{compact ? "中文" : "中文听写"}</option>
      <option className={compact ? "bg-card" : undefined} value="en-US">{compact ? "English" : "English dictation"}</option>
    </select>
  );
  return <div className="flex flex-wrap items-center gap-1.5 text-xs">
    {compact ? (
      <div className="relative rounded-lg bg-muted/65 text-muted-foreground">
        <Languages aria-hidden="true" className="pointer-events-none absolute left-2 top-2.5 size-3.5" />
        {controls}
        <ChevronDown aria-hidden="true" className="pointer-events-none absolute right-2 top-2.5 size-3.5" />
      </div>
    ) : controls}
    <button type="button" disabled={disabled || ["checking", "installing", "stopping"].includes(state.phase)}
      aria-label={compact ? actionLabel : undefined} title={compact ? actionLabel : undefined}
      onClick={() => listening ? session.current?.stop() : downloadable ? void session.current?.install() : void session.current?.start()}
      className={compact ? `inline-flex h-8 items-center gap-1 rounded-lg px-2 outline-offset-2 hover:bg-muted focus-visible:outline-primary disabled:opacity-50 ${
        listening ? "bg-accent text-accent-foreground" : "text-muted-foreground hover:text-foreground"
      }` : undefined}>
      {compact && <Icon className="size-3.5 shrink-0" aria-hidden="true" />}
      {compact && !listening && !downloadable ? "听写" : actionLabel}
    </button>
    {(listening || state.phase === "checking") && (
      <button type="button" className={compact ? "rounded-md p-1 text-muted-foreground hover:text-foreground" : undefined}
        onClick={() => session.current?.cancel()}>取消听写</button>
    )}
    <span role="status" className={compact ? (status ? "basis-full break-words text-muted-foreground" : "sr-only") : undefined}>{status}</span>
  </div>;
}
