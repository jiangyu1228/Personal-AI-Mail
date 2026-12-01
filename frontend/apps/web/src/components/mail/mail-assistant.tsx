"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowUp, ChevronLeft, ChevronRight, Mail, PanelRight, PanelRightClose, PenLine, Reply, Search, Sparkles, X } from "lucide-react";

import { detectAssistantAction, type AssistantAction } from "@/lib/assistant-actions";
import { parseAssistantSearch, type AssistantSearchResult } from "@/lib/assistant-search";
import type { MailMessageDetail, MailMessageListItem } from "@/lib/api-client";
import { splitSearchTerms } from "@/lib/format";
import { HighlightedText, type AdvancedFilterState } from "./advanced-search-panel";
import { DictationControl } from "./dictation-control";

type WritingAction = Exclude<AssistantAction, "search">;

interface AssistantProps {
  obscured: boolean;
  query: string;
  filters: AdvancedFilterState;
  messages: MailMessageListItem[];
  loading: boolean;
  error: string | null;
  total: number;
  page: number;
  pages: number;
  selected: MailMessageDetail | null;
  hasDraft: boolean;
  onSearch: (query: string, filters: AdvancedFilterState) => void;
  onSelect: (message: MailMessageListItem) => void;
  onUnselect: () => void;
  onPage: (page: number) => void;
  onWrite: (action: WritingAction, instruction: string) => boolean;
  onResumeDraft: () => void;
}

const modes = [
  { key: "search", label: "找邮件", icon: Search },
  { key: "compose", label: "写新信", icon: PenLine },
  { key: "reply", label: "回复这封", icon: Reply },
] as const;

const sourceNames = { subject: "主题", sender: "发件人", body: "正文", ai: "AI 摘要" };

/** 将查询状态映射到可移除的条件，同时保留现有收件箱的账号、分类和回收站范围。 */
function searchChips(query: string, filters: AdvancedFilterState, apply: AssistantProps["onSearch"]) {
  const terms = splitSearchTerms(query);
  const chips = terms.map((term, index) => ({
    label: term,
    remove: () => apply(terms.filter((_, position) => position !== index).join(" "), filters),
  }));
  if (filters.sender) chips.push({ label: `发件人 ${filters.sender}`, remove: () => apply(query, { ...filters, sender: "" }) });
  if (filters.hasAttachment !== "any") chips.push({
    label: filters.hasAttachment === "yes" ? "有附件" : "无附件",
    remove: () => apply(query, { ...filters, hasAttachment: "any" }),
  });
  if (filters.dateFrom || filters.dateTo) chips.push({
    label: `${filters.dateFrom || "不限"} 至 ${filters.dateTo || "不限"}`,
    remove: () => apply(query, { ...filters, dateFrom: "", dateTo: "" }),
  });
  return chips;
}

/** 浮窗、侧栏与手机底部面板共享同一份页面内会话，审批和邮件详情留在既有界面。 */
export function MailAssistant(props: AssistantProps) {
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [mode, setMode] = useState<AssistantAction | null>(null);
  const [input, setInput] = useState("");
  const [searched, setSearched] = useState(false);
  const [notice, setNotice] = useState("");
  const [history, setHistory] = useState<string[]>([]);
  const [replacement, setReplacement] = useState<{ query: string; filters: AdvancedFilterState } | null>(null);
  const [pendingChoices, setPendingChoices] = useState<{text: string; parsed: AssistantSearchResult} | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const { selected, filters, query, onSearch, obscured } = props;

  useEffect(() => {
    if (open && !obscured) inputRef.current?.focus({ preventScroll: true });
  }, [open, obscured]);

  function close() {
    setOpen(false);
    requestAnimationFrame(() => trigger.current?.focus({ preventScroll: true }));
  }

  function remember(text: string) {
    if (text) setHistory((previous) => [text, ...previous.filter((item) => item !== text)].slice(0, 12));
    setInput("");
    setMode(null);
    setNotice("");
    setReplacement(null);
  }

  function submit() {
    const text = input.trim();
    setPendingChoices(null);
    const action = mode ?? detectAssistantAction(text);
    setNotice("");
    setReplacement(null);
    if (!action) {
      setNotice("请选择找邮件、写新信或回复这封，再继续。");
      return;
    }
    if (action !== "search") {
      if (action === "reply" && (!selected || selected.deleted_at)) {
        setNotice("请先选中一封可回复的邮件。");
      } else if (action === "revise" && !props.hasDraft) {
        setNotice("请先写一封草稿，再提出修改要求。");
      } else if (props.onWrite(action, text)) {
        remember(text);
      }
      return;
    }
    applySearch(text, parseAssistantSearch(text));
  }

  /** 逐一解决互斥条件，再与收件箱现有筛选比较。 */
  function applySearch(text: string, parsed: AssistantSearchResult) {
    if (parsed.choices?.length) {
      setPendingChoices({text, parsed});
      return;
    }
    setPendingChoices(null);
    if (parsed.query.length > 200 || parsed.query.trim().split(/\s+/).length > 5) {
      setNotice("请将关键词缩短至 200 个字符、五个词以内。");
      return;
    }
    const next = { ...filters };
    if (parsed.sender !== undefined) next.sender = parsed.sender;
    if (parsed.hasAttachment !== undefined) next.hasAttachment = parsed.hasAttachment ? "yes" : "no";
    if (parsed.dateFrom || parsed.dateTo) {
      next.dateFrom = parsed.dateFrom || "";
      next.dateTo = parsed.dateTo || "";
    }
    if ((filters.sender && next.sender !== filters.sender) ||
        (filters.hasAttachment !== "any" && next.hasAttachment !== filters.hasAttachment) ||
        (filters.dateFrom && next.dateFrom !== filters.dateFrom) ||
        (filters.dateTo && next.dateTo !== filters.dateTo)) {
      setReplacement({ query: parsed.query, filters: next });
      return;
    }
    onSearch(parsed.query, next);
    setSearched(true);
    remember(text);
  }

  if (obscured) return null;
  if (!open) return (
    <button type="button" ref={trigger} aria-label="打开邮件助手" aria-expanded={false}
      onClick={() => setOpen(true)}
      className="btn-primary-glow fixed right-4 bottom-5 z-30 inline-flex h-11 items-center gap-2 rounded-full px-4 text-sm font-semibold text-white shadow-lg focus-visible:outline-2">
      <Sparkles aria-hidden="true" className="size-4" /> 邮件助手
    </button>
  );

  const chips = searchChips(query, filters, onSearch);
  return (
    <aside aria-label="邮件助手" onKeyDown={(event) => {
      if (event.key === "Escape") { event.stopPropagation(); close(); }
    }} className={`fixed inset-x-0 bottom-0 z-30 flex max-h-[80dvh] flex-col overflow-hidden rounded-t-2xl border bg-background shadow-2xl md:inset-x-auto md:rounded-2xl ${
      pinned ? "md:static md:z-auto md:h-full md:max-h-full md:w-80 md:shrink-0 xl:w-96" : "md:right-5 md:bottom-5 md:w-96"
    }`}>
      <header className="flex shrink-0 items-center gap-2 border-b px-4 py-3">
        <Sparkles aria-hidden="true" className="size-4 text-primary" />
        <h2 className="flex-1 font-semibold">邮件助手</h2>
        {props.hasDraft && <button type="button" onClick={props.onResumeDraft} className="text-xs text-primary hover:underline">继续草稿</button>}
        <button type="button" onClick={() => setPinned(!pinned)} aria-label={pinned ? "切换为浮窗" : "固定到侧栏"} title={pinned ? "切换为浮窗" : "固定到侧栏"} className="hidden rounded p-1.5 hover:bg-muted md:block">
          {pinned ? <PanelRightClose className="size-4" /> : <PanelRight className="size-4" />}
        </button>
        <button type="button" aria-label="收起邮件助手" onClick={close} className="rounded p-1.5 hover:bg-muted"><X className="size-4" /></button>
      </header>
      <div className="min-h-0 space-y-3 overflow-y-auto px-4 py-3">
        {selected && <div className="flex items-center gap-2 rounded-lg bg-muted px-2 py-1.5 text-xs">
          <Mail aria-hidden="true" className="size-3.5 shrink-0" />
          <span className="min-w-0 flex-1 truncate" title={`${selected.sender} · ${selected.subject}`}>关联邮件 · {selected.sender} · {selected.subject || "无主题"}</span>
          <button type="button" onClick={props.onUnselect} aria-label="解除关联邮件" className="p-1"><X className="size-3" /></button>
        </div>}
        <div className="flex gap-1.5" role="group" aria-label="选择助手操作">
          {modes.map(({ key, label, icon: Icon }) => (
            <button type="button" key={key} aria-pressed={mode === key} onClick={() => {
              setMode(mode === key ? null : key); setNotice(""); setReplacement(null); inputRef.current?.focus();
            }} className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs ${mode === key ? "border-primary bg-primary/10 text-primary" : "hover:bg-muted"}`}>
              <Icon className="size-3.5" aria-hidden="true" />{label}
            </button>
          ))}
        </div>
        {searched && <section aria-label="助手搜索结果" className="space-y-2">
          {chips.length > 0 && <div className="flex flex-wrap gap-1">
            {chips.map(({ label, remove }, index) => <button type="button" key={`${index}-${label}`} onClick={remove} aria-label={`移除条件 ${label}`}
              className="inline-flex items-center gap-1 rounded-full bg-muted px-2 py-1 text-xs hover:text-primary">{label}<X className="size-3" /></button>)}
          </div>}
          {props.error ? <p role="alert" className="text-sm text-destructive">{props.error}</p>
            : props.loading ? <p role="status" className="text-xs text-muted-foreground">正在查找邮件…</p>
            : <>
              <div className="flex items-center justify-between text-xs text-muted-foreground">
                <span role="status">{props.total ? `找到 ${props.total} 封邮件` : "当前范围内没有匹配邮件"}</span>
                {props.pages > 1 && <span className="flex items-center gap-1">
                  <button type="button" aria-label="上一页搜索结果" disabled={props.page === 1} onClick={() => props.onPage(props.page - 1)}><ChevronLeft className="size-4" /></button>
                  {props.page}/{props.pages}
                  <button type="button" aria-label="下一页搜索结果" disabled={props.page >= props.pages} onClick={() => props.onPage(props.page + 1)}><ChevronRight className="size-4" /></button>
                </span>}
              </div>
              <ul className="max-h-56 divide-y overflow-y-auto">{props.messages.map((message) => <li key={message.id}>
                <button type="button" onClick={() => props.onSelect(message)} className="w-full rounded py-2 text-left hover:bg-muted/60">
                  <span className="block truncate text-sm font-medium">{message.subject || "无主题"}</span>
                  <span className="block truncate text-xs text-muted-foreground">{message.sender}</span>
                  <span className="line-clamp-2 text-xs">{message.match_excerpt && `${sourceNames[message.match_excerpt.source]} · `}
                    <HighlightedText text={message.match_excerpt?.text || message.snippet || message.ai_summary || ""} terms={splitSearchTerms(query)} />
                  </span>
                </button>
              </li>)}</ul>
            </>}
        </section>}
        {history.length > 0 && <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">最近的要求</summary>
          {history.map((entry) => <button type="button" key={entry} onClick={() => {
            setInput(entry); setMode(null); setReplacement(null); setNotice(""); inputRef.current?.focus();
          }} className="block w-full truncate py-1 text-left hover:text-primary">{entry}</button>)}
        </details>}
      </div>
      <form className="shrink-0 space-y-2 border-t p-3 pb-[max(.75rem,env(safe-area-inset-bottom))]" onSubmit={(event) => { event.preventDefault(); submit(); }}>
        {pendingChoices && input.trim() === pendingChoices.text && (!mode || mode === "search") && <fieldset>
          <legend className="text-xs">请选择要使用的条件</legend>
          {pendingChoices.parsed.choices?.[0].map((choice, index) => <button className="mr-2 rounded border px-2 py-1 text-xs" type="button" key={index} onClick={() => applySearch(pendingChoices.text, {
            ...pendingChoices.parsed, ...choice.fields, choices: pendingChoices.parsed.choices?.slice(1),
          })}>{choice.label}</button>)}
        </fieldset>}
        {notice && <p role="status" className="text-xs text-muted-foreground">{notice}</p>}
        {replacement && <div role="status" className="space-y-1 text-xs">
          <p>新要求与当前筛选条件不同。新条件为 {searchChips(replacement.query, replacement.filters, onSearch).map((chip) => chip.label).join("、")}。</p>
          <button type="button" className="mr-3 text-primary" onClick={() => { onSearch(replacement.query, replacement.filters); setSearched(true); remember(input.trim()); }}>采用新条件</button>
          <button type="button" onClick={() => setReplacement(null)}>保留现有筛选</button>
        </div>}
        <textarea ref={inputRef} aria-label="邮件助手指令" value={input} maxLength={500} rows={2}
          placeholder={mode === "search" ? "例如：找 Alex 上周发来的报价邮件" : "输入要求，或使用麦克风口述…"}
          onChange={(event) => { setInput(event.target.value); setReplacement(null); }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault(); submit();
            }
          }}
          className="w-full resize-none rounded-xl border bg-background px-3 py-2 text-sm outline-offset-2 focus-visible:outline-primary" />
        <div className="flex items-end justify-between gap-2">
          <DictationControl targetRef={inputRef} value={input} onChange={(next) => { setInput(next); setReplacement(null); }} />
          <button type="submit" disabled={!input.trim() && !mode} aria-label="提交助手要求"
            className="inline-flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground disabled:opacity-40"><ArrowUp className="size-4" /></button>
        </div>
      </form>
    </aside>
  );
}
