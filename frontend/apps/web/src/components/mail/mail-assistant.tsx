"use client";

import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { ArrowUp, ArrowUpRight, ChartBar, ChevronDown, ChevronLeft, ChevronRight, GripVertical, Mail, PanelRight, PanelRightClose, PenLine, Reply, RotateCcw, Search, X } from "lucide-react";

import { detectAssistantAction, type AssistantAction } from "@/lib/assistant-actions";
import { assistantMatchSourceLabels, clampAssistantPosition, summarizeAssistantMatches, type AssistantPosition } from "@/lib/assistant-layout";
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

const desktopAssistant = "(min-width: 768px)";
const attachmentSearch = "找有附件的邮件";
const iconButton = "size-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground outline-offset-2 transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-primary disabled:opacity-40";
const windowButton = "size-8 shrink-0 items-center justify-center rounded-lg text-slate-300 outline-offset-2 transition-colors hover:bg-white/10 hover:text-white focus-visible:outline-sky-300";
const matchColors: Record<keyof typeof assistantMatchSourceLabels, string> = {
  body: "bg-primary",
  subject: "bg-sky-500 dark:bg-sky-400",
  sender: "bg-indigo-400 dark:bg-indigo-300",
  ai: "bg-teal-500 dark:bg-teal-400",
  unlabeled: "bg-muted-foreground/60",
};

/** 使用布局尺寸夹住浮窗，忽略展开动画造成的瞬时位移。 */
function visiblePosition(panel: HTMLElement, position: AssistantPosition) {
  return clampAssistantPosition(
    position,
    { width: panel.offsetWidth, height: panel.offsetHeight },
    { width: document.documentElement.clientWidth, height: document.documentElement.clientHeight },
  );
}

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

/** 分布条以本页邮件总数为分母，图例以文本标出每种来源及数量。 */
function MatchChart({ messages, expanded, onToggle }: {
  messages: MailMessageListItem[];
  expanded: boolean;
  onToggle: () => void;
}) {
  const chartId = useId();
  const matches = summarizeAssistantMatches(messages);
  return (
    <div className="rounded-xl border border-primary/20 bg-accent/50">
      <button type="button" aria-expanded={expanded} aria-controls={chartId} onClick={onToggle}
        className="flex min-h-10 w-full items-center gap-2 rounded-xl px-3 text-left text-xs outline-offset-2 hover:bg-accent/80 focus-visible:outline-primary">
        <ChartBar aria-hidden="true" className="size-4 text-primary" />
        <span className="text-[13px] font-semibold">摘录来源</span>
        <span className="ml-auto tabular-nums text-muted-foreground">本页 {messages.length} 封</span>
        <ChevronDown aria-hidden="true" className={`size-4 text-muted-foreground motion-safe:transition-transform ${expanded ? "rotate-180" : ""}`} />
      </button>
      <div id={chartId} hidden={!expanded}>
        {expanded && <div className="assistant-chart space-y-3 border-t border-primary/10 px-3 py-3">
          <div aria-hidden="true" className="overflow-hidden rounded-full bg-muted">
            <div className="assistant-chart-bar flex h-3">
              {matches.map(({ source, count }) => <span key={source} className={`shrink-0 ${matchColors[source]}`}
                style={{ width: `${count / messages.length * 100}%` }} />)}
            </div>
          </div>
          <ul aria-label="当前页摘录来源" className="grid grid-cols-2 gap-x-4 gap-y-2 text-xs">
            {matches.map(({ source, label, count }) => (
              <li key={source} className="flex items-center gap-1.5">
                <span aria-hidden="true" className={`size-2 shrink-0 rounded-sm ${matchColors[source]}`} />
                <span>{label}</span>
                <span className="ml-auto whitespace-nowrap tabular-nums text-muted-foreground">{count} 封</span>
              </li>
            ))}
          </ul>
        </div>}
      </div>
    </div>
  );
}

/** 浮窗、侧栏与手机底部面板共享同一份页面内会话，审批和邮件详情留在既有界面。 */
export function MailAssistant(props: AssistantProps) {
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [position, setPosition] = useState<AssistantPosition | null>(null);
  const [dragging, setDragging] = useState(false);
  const [mode, setMode] = useState<AssistantAction | null>(null);
  const [input, setInput] = useState("");
  const [searched, setSearched] = useState(false);
  const [chartOpen, setChartOpen] = useState(true);
  const [notice, setNotice] = useState("");
  const [history, setHistory] = useState<string[]>([]);
  const [replacement, setReplacement] = useState<{ query: string; filters: AdvancedFilterState } | null>(null);
  const [pendingChoices, setPendingChoices] = useState<{text: string; parsed: AssistantSearchResult} | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const panelRef = useRef<HTMLElement>(null);
  const gripRef = useRef<HTMLButtonElement>(null);
  const drag = useRef<{ pointerId: number; x: number; y: number; start: AssistantPosition } | null>(null);
  const gripHintId = useId();
  const { selected, filters, query, onSearch, obscured } = props;
  const floating = open && !obscured && !pinned;

  useEffect(() => {
    if (open && !obscured) inputRef.current?.focus({ preventScroll: true });
  }, [open, obscured]);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    if (!floating || !panel) {
      drag.current = null;
      setDragging(false);
      return;
    }
    const desktop = window.matchMedia(desktopAssistant);
    const fitPosition = () => {
      if (!desktop.matches) {
        drag.current = null;
        setDragging(false);
        return;
      }
      setPosition((previous) => {
        if (!previous) return previous;
        const fitted = visiblePosition(panel, previous);
        return fitted.left === previous.left && fitted.top === previous.top ? previous : fitted;
      });
    };
    fitPosition();
    const observer = new ResizeObserver(fitPosition);
    observer.observe(panel);
    window.addEventListener("resize", fitPosition);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", fitPosition);
    };
  }, [floating]);

  /** 捕获主指针，确保拖出标题栏后仍可以继续移动。 */
  function startDrag(event: PointerEvent<HTMLDivElement>) {
    const panel = panelRef.current;
    if (!panel || pinned || !window.matchMedia(desktopAssistant).matches || !event.isPrimary || event.button !== 0) return;
    const { left, top } = panel.getBoundingClientRect();
    drag.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, start: { left, top } };
    event.currentTarget.setPointerCapture(event.pointerId);
    setDragging(true);
  }

  /** 每次从可见位置应用指针增量，使贴边后反向拖动也立即跟随。 */
  function moveDrag(event: PointerEvent<HTMLDivElement>) {
    const pointer = drag.current;
    const panel = panelRef.current;
    if (!pointer || pointer.pointerId !== event.pointerId || !panel) return;
    const deltaX = event.clientX - pointer.x;
    const deltaY = event.clientY - pointer.y;
    pointer.x = event.clientX;
    pointer.y = event.clientY;
    setPosition((previous) => {
      const { left, top } = previous ?? pointer.start;
      return visiblePosition(panel, { left: left + deltaX, top: top + deltaY });
    });
  }

  /** 松开、取消或失去捕获时保留最后一次可见位置。 */
  function endDrag(event: PointerEvent<HTMLDivElement>) {
    if (drag.current?.pointerId !== event.pointerId) return;
    drag.current = null;
    setDragging(false);
  }

  /** 在移动手柄上用方向键调整位置，Home 返回右下角。 */
  function moveWithKeyboard(event: KeyboardEvent<HTMLButtonElement>) {
    const panel = panelRef.current;
    if (!panel) return;
    if (event.key === "Home") {
      event.preventDefault();
      setPosition(null);
      return;
    }
    const offsets = {
      ArrowLeft: { left: -16, top: 0 },
      ArrowRight: { left: 16, top: 0 },
      ArrowUp: { left: 0, top: -16 },
      ArrowDown: { left: 0, top: 16 },
    };
    if (!Object.hasOwn(offsets, event.key)) return;
    event.preventDefault();
    const { left, top } = panel.getBoundingClientRect();
    const offset = offsets[event.key as keyof typeof offsets];
    setPosition(visiblePosition(panel, { left: left + offset.left, top: top + offset.top }));
  }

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

  /** 新提交的助手搜索重新展示图表，分页和移除单个筛选则保留展开状态。 */
  function runSearch(text: string, nextQuery: string, nextFilters: AdvancedFilterState) {
    onSearch(nextQuery, nextFilters);
    setSearched(true);
    setChartOpen(true);
    remember(text);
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
    runSearch(text, parsed.query, next);
  }

  if (obscured) return null;
  if (!open) return (
    <button type="button" ref={trigger} aria-label="打开邮件助手" aria-expanded={false}
      onClick={() => setOpen(true)}
      className="fixed bottom-5 right-4 z-30 inline-flex h-11 items-center gap-2 rounded-xl border border-white/20 bg-slate-900 pl-1.5 pr-3 text-sm font-semibold text-white shadow-lg outline-offset-2 hover:bg-slate-800 focus-visible:outline-primary motion-safe:transition-transform motion-safe:hover:-translate-y-0.5 motion-safe:active:translate-y-0 dark:bg-slate-950 dark:hover:bg-slate-900">
      <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-blue-400/20 text-blue-200">
        <Mail aria-hidden="true" className="size-4" />
      </span>
      邮件助手
    </button>
  );

  const chips = searchChips(query, filters, onSearch);
  const searchTerms = splitSearchTerms(query);
  const movedStyle = floating && position ? ({
    "--assistant-left": `${position.left}px`,
    "--assistant-top": `${position.top}px`,
  } as CSSProperties) : undefined;
  return (
    <aside ref={panelRef} aria-label="邮件助手" data-dragging={dragging} style={movedStyle} onKeyDown={(event) => {
      if (event.key === "Escape") { event.stopPropagation(); close(); }
    }} className={`assistant-window group fixed inset-x-0 bottom-0 z-30 flex max-h-[80dvh] flex-col overflow-hidden rounded-t-2xl border bg-card text-card-foreground shadow-2xl md:rounded-2xl ${
      pinned ? "md:static md:z-auto md:h-full md:max-h-full md:w-80 md:shrink-0 md:shadow-lg xl:w-96"
        : `md:w-[416px] md:max-h-[min(720px,calc(100dvh_-_40px))] ${
          movedStyle ? "md:left-[var(--assistant-left)] md:top-[var(--assistant-top)] md:right-auto md:bottom-auto"
            : "md:left-auto md:right-5 md:bottom-5"
        }`
    }`}>
      <header className="flex min-h-16 shrink-0 items-center gap-1 border-b border-white/10 bg-slate-900 px-3 py-3 text-white dark:bg-slate-950 md:px-4">
        <div onPointerDown={startDrag} onPointerMove={moveDrag} onPointerUp={endDrag}
          onPointerCancel={endDrag} onLostPointerCapture={endDrag}
          className={`flex min-w-0 flex-1 items-center gap-2 ${pinned ? "" : "md:touch-none md:select-none"} ${
            pinned ? "" : dragging ? "md:cursor-grabbing" : "md:cursor-grab"
          }`}>
          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-blue-400/20 text-blue-200">
            <Mail aria-hidden="true" className="size-[18px]" />
          </span>
          <h2 className="truncate text-base font-semibold">邮件助手</h2>
          {!pinned && <>
            <button type="button" ref={gripRef} aria-label="拖动邮件助手" aria-describedby={gripHintId}
              aria-keyshortcuts="ArrowUp ArrowDown ArrowLeft ArrowRight Home"
              title="拖动移动，方向键调整，Home 复位" onKeyDown={moveWithKeyboard}
              className="ml-1 hidden h-8 shrink-0 cursor-inherit items-center gap-0.5 rounded-lg border border-white/20 bg-white/10 px-1.5 text-xs font-medium text-slate-100 outline-offset-2 transition-colors hover:bg-white/20 focus-visible:outline-sky-300 group-data-[dragging=true]:bg-white/20 md:inline-flex">
              <GripVertical aria-hidden="true" className="size-4" />
              拖动
            </button>
            <span id={gripHintId} className="sr-only">用方向键移动浮窗，按 Home 返回默认位置。</span>
          </>}
        </div>
        {props.hasDraft && <button type="button" onClick={props.onResumeDraft} className="shrink-0 rounded-lg px-1.5 py-2 text-xs text-blue-200 outline-offset-2 hover:underline focus-visible:outline-sky-300">继续草稿</button>}
        {!pinned && position && <button type="button" aria-label="恢复默认位置" title="恢复默认位置" onClick={() => {
          setPosition(null);
          gripRef.current?.focus({ preventScroll: true });
        }} className={`${windowButton} hidden md:inline-flex`}>
          <RotateCcw aria-hidden="true" className="size-4" />
        </button>}
        <button type="button" onClick={() => setPinned(!pinned)} aria-label={pinned ? "切换为浮窗" : "固定到侧栏"} title={pinned ? "切换为浮窗" : "固定到侧栏"} className={`${windowButton} hidden md:inline-flex`}>
          {pinned ? <PanelRightClose className="size-4" /> : <PanelRight className="size-4" />}
        </button>
        <button type="button" aria-label="收起邮件助手" title="收起邮件助手" onClick={close} className={`${windowButton} inline-flex`}><X aria-hidden="true" className="size-4" /></button>
      </header>
      <div className="flex min-h-0 flex-col overflow-y-auto overscroll-contain pb-[max(1rem,env(safe-area-inset-bottom))]">
        <div className="shrink-0 space-y-3 px-4 pt-4">
          <div className="grid grid-cols-3 gap-1 rounded-xl border bg-muted/50 p-1" role="group" aria-label="选择助手操作">
            {modes.map(({ key, label, icon: Icon }) => (
              <button type="button" key={key} aria-pressed={mode === key} onClick={() => {
                setMode(mode === key ? null : key); setNotice(""); setReplacement(null); inputRef.current?.focus();
              }} className={`inline-flex h-9 min-w-0 items-center justify-center gap-1 whitespace-nowrap rounded-lg px-1 text-[13px] font-medium outline-offset-2 transition-colors focus-visible:outline-primary ${
                mode === key ? "bg-card text-primary shadow-sm ring-1 ring-primary/20" : "text-muted-foreground hover:bg-card/70 hover:text-foreground"
              }`}>
                <Icon className="size-4 shrink-0" aria-hidden="true" />{label}
              </button>
            ))}
          </div>
          {selected && <div className="flex items-center gap-2 rounded-lg border bg-muted/35 px-2.5 py-1.5 text-xs">
            <Mail aria-hidden="true" className="size-3.5 shrink-0" />
            <span className="min-w-0 flex-1 truncate" title={`${selected.sender} · ${selected.subject}`}>关联邮件 · {selected.sender} · {selected.subject || "无主题"}</span>
            <button type="button" onClick={props.onUnselect} aria-label="解除关联邮件" className="rounded p-1 text-muted-foreground hover:bg-muted"><X aria-hidden="true" className="size-3" /></button>
          </div>}
          <form className="space-y-2" onSubmit={(event) => { event.preventDefault(); submit(); }}>
            <div className="overflow-hidden rounded-xl border bg-card focus-within:border-primary/60">
              <textarea ref={inputRef} aria-label="邮件助手指令" value={input} maxLength={500} rows={2}
                placeholder={mode === "search" ? "例如：找 Alex 上周发来的报价邮件" : "输入要求，或使用麦克风口述…"}
                onChange={(event) => { setInput(event.target.value); setReplacement(null); }}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault(); submit();
                  }
                }}
                className="block w-full resize-none bg-transparent px-3 py-2.5 text-sm outline-none placeholder:text-muted-foreground" />
              <div className="flex items-start gap-2 border-t border-border/60 p-2">
                <div className="min-w-0 flex-1">
                  <DictationControl compact targetRef={inputRef} value={input} onChange={(next) => { setInput(next); setReplacement(null); }} />
                </div>
                <button type="submit" disabled={!input.trim() && !mode} aria-label="提交助手要求" title="提交助手要求"
                  className="inline-flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground outline-offset-2 transition-colors enabled:hover:bg-primary/90 focus-visible:outline-primary disabled:bg-muted disabled:text-muted-foreground">
                  <ArrowUp aria-hidden="true" className="size-4" />
                </button>
              </div>
            </div>
            {pendingChoices && input.trim() === pendingChoices.text && (!mode || mode === "search") && <fieldset>
              <legend className="text-xs">请选择要使用的条件</legend>
              {pendingChoices.parsed.choices?.[0].map((choice, index) => <button className="mr-2 rounded border px-2 py-1 text-xs" type="button" key={index} onClick={() => applySearch(pendingChoices.text, {
                ...pendingChoices.parsed, ...choice.fields, choices: pendingChoices.parsed.choices?.slice(1),
              })}>{choice.label}</button>)}
            </fieldset>}
            {notice && <p role="status" className="text-xs text-muted-foreground">{notice}</p>}
            {replacement && <div role="status" className="space-y-1 text-xs">
              <p>新要求与当前筛选条件不同。新条件为 {searchChips(replacement.query, replacement.filters, onSearch).map((chip) => chip.label).join("、")}。</p>
              <button type="button" className="mr-3 text-primary" onClick={() => runSearch(input.trim(), replacement.query, replacement.filters)}>采用新条件</button>
              <button type="button" onClick={() => setReplacement(null)}>保留现有筛选</button>
            </div>}
          </form>
          {!searched && !history.length && !input.trim() && (!mode || mode === "search") &&
            <button type="button" onClick={() => {
              inputRef.current?.focus({ preventScroll: true });
              setInput(attachmentSearch);
              applySearch(attachmentSearch, parseAssistantSearch(attachmentSearch));
            }} className="inline-flex min-h-8 items-center gap-1.5 rounded-lg border bg-muted/40 px-2.5 text-xs font-medium text-foreground outline-offset-2 transition-colors hover:border-primary/40 hover:bg-accent focus-visible:outline-primary">
              <Search aria-hidden="true" className="size-3.5 text-primary" />
              {attachmentSearch}
              <ArrowUpRight aria-hidden="true" className="size-3.5 text-muted-foreground" />
            </button>}
        </div>
        {(searched || history.length > 0) && <div className="min-h-16 space-y-3 overflow-y-auto px-4 pt-3">
          {searched && <section aria-label="助手搜索结果" className="space-y-2">
            {chips.length > 0 && <div className="flex flex-wrap gap-1">
              {chips.map(({ label, remove }, index) => <button type="button" key={`${index}-${label}`} onClick={remove} aria-label={`移除条件 ${label}`}
                className="inline-flex max-w-full items-center gap-1 rounded-full bg-muted px-2 py-1 text-xs hover:text-primary">
                <span className="truncate">{label}</span><X aria-hidden="true" className="size-3 shrink-0" />
              </button>)}
            </div>}
            {props.error ? <p role="alert" className="text-sm text-destructive">{props.error}</p>
              : props.loading ? <p role="status" className="text-xs text-muted-foreground">正在查找邮件…</p>
              : <>
                <div className="flex min-h-8 items-center justify-between gap-2 text-xs text-muted-foreground">
                  <span role="status" className={props.total ? "text-sm font-semibold text-foreground" : ""}>
                    {props.total ? `找到 ${props.total} 封邮件` : "当前范围内没有匹配邮件"}
                  </span>
                  {props.pages > 1 && <span className="flex shrink-0 items-center gap-1 tabular-nums">
                    <button type="button" aria-label="上一页搜索结果" className={`${iconButton} inline-flex`} disabled={props.page === 1} onClick={() => props.onPage(props.page - 1)}><ChevronLeft aria-hidden="true" className="size-4" /></button>
                    {props.page}/{props.pages}
                    <button type="button" aria-label="下一页搜索结果" className={`${iconButton} inline-flex`} disabled={props.page >= props.pages} onClick={() => props.onPage(props.page + 1)}><ChevronRight aria-hidden="true" className="size-4" /></button>
                  </span>}
                </div>
                {props.messages.length > 0 && <>
                  <MatchChart messages={props.messages} expanded={chartOpen} onToggle={() => setChartOpen((previous) => !previous)} />
                  <ul className="divide-y rounded-xl border">{props.messages.map((message) => {
                    const excerpt = message.match_excerpt;
                    const snippet = excerpt?.text || message.snippet || message.ai_summary;
                    const sourceLabel = excerpt && Object.hasOwn(assistantMatchSourceLabels, excerpt.source)
                      ? assistantMatchSourceLabels[excerpt.source] : "";
                    return <li key={message.id}>
                      <button type="button" onClick={() => props.onSelect(message)}
                        className="flex w-full items-center gap-2 rounded-xl px-3 py-2.5 text-left outline-offset-[-2px] transition-colors hover:bg-muted/55 focus-visible:outline-primary">
                        <span className="min-w-0 flex-1 space-y-1">
                          <span className="flex items-center gap-2">
                            <span className="min-w-0 flex-1 truncate text-sm font-medium">{message.subject || "无主题"}</span>
                            {sourceLabel && <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">{sourceLabel}</span>}
                          </span>
                          <span className="block truncate text-xs text-muted-foreground">{message.sender}</span>
                          {snippet && <span className="line-clamp-2 break-words text-xs text-muted-foreground">
                            <HighlightedText text={snippet} terms={searchTerms} />
                          </span>}
                        </span>
                        <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
                      </button>
                    </li>;
                  })}</ul>
                </>}
              </>}
          </section>}
          {history.length > 0 && <details className="text-xs text-muted-foreground">
            <summary className="cursor-pointer">最近的要求</summary>
            {history.map((entry) => <button type="button" key={entry} onClick={() => {
              setInput(entry); setMode(null); setReplacement(null); setNotice(""); inputRef.current?.focus();
            }} className="block w-full truncate py-1 text-left hover:text-primary">{entry}</button>)}
          </details>}
        </div>}
      </div>
    </aside>
  );
}
