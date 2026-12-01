"use client";

import { useEffect, useRef, useState, type RefObject } from "react";
import { flushSync } from "react-dom";
import { createLocalDictation, insertDictationText, type DictationLanguage, type DictationState, type LocalSpeechHost } from "@/lib/local-dictation";

/** 语言包安装和麦克风启动均由用户触发，卸载时取消旧回调。 */
export function DictationControl({targetRef, onChange, disabled}: {targetRef: RefObject<HTMLInputElement | HTMLTextAreaElement | null>; value: string; onChange: (text: string) => void; disabled?: boolean}) {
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
  return <div className="flex flex-wrap items-center gap-2 text-xs">
    <select aria-label="听写语言" value={language} onChange={event => setLanguage(event.target.value as DictationLanguage)}><option value="zh-CN">中文听写</option><option value="en-US">English dictation</option></select>
    <button type="button" disabled={disabled || ["checking", "installing", "stopping"].includes(state.phase)} onClick={() => listening ? session.current?.stop() : state.phase === "downloadable" ? void session.current?.install() : void session.current?.start()}>{listening ? "停止听写" : state.phase === "downloadable" ? "安装语言包" : "开始听写"}</button>
    {(listening || state.phase === "checking") && <button type="button" onClick={() => session.current?.cancel()}>取消听写</button>}
    <span role="status">{state.interim || state.message}</span>
  </div>;
}
