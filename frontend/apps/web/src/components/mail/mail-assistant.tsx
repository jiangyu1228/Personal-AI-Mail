"use client";

import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { ArrowUp, ArrowUpRight, ChartBar, ChevronDown, ChevronLeft, ChevronRight, GripVertical, Mail, Maximize2, Minimize2, Minus, PanelRight, PanelRightClose, PenLine, Reply, Search, X } from "lucide-react";

import { detectAssistantAction, type AssistantAction } from "@/lib/assistant-actions";
import { assistantMatchSourceLabels, clampAssistantPosition, summarizeAssistantMatches, type AssistantPosition } from "@/lib/assistant-layout";
import { assistantSearchError, parseAssistantSearch, type AssistantSearchResult } from "@/lib/assistant-search";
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
const dragThreshold = 6;
const attachmentSearch = "找有附件的邮件";
const iconButton = "size-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground outline-offset-2 transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-primary disabled:opacity-40";
const windowButton = "size-10 shrink-0 items-center justify-center rounded-lg text-muted-foreground outline-offset-2 transition-colors hover:bg-primary/10 hover:text-foreground focus-visible:outline-primary md:size-8";
const matchColors: Record<keyof typeof assistantMatchSourceLabels, string> = {
  body: "bg-primary",
  subject: "bg-sky-500 dark:bg-sky-400",
  sender: "bg-indigo-400 dark:bg-indigo-300",
  ai: "bg-teal-500 dark:bg-teal-400",
  unlabeled: "bg-muted-foreground/60",
};

/** 根据布局尺寸限制图标或窗口的位置，忽略动画造成的瞬时位移。 */
function visiblePosition(target: HTMLElement, position: AssistantPosition) {
  return clampAssistantPosition(
    position,
    { width: target.offsetWidth, height: target.offsetHeight },
    { width: document.documentElement.clientWidth, height: document.documentElement.clientHeight },
  );
}

/** 将查询状态映射到可移除的条件，同时保留现有收件箱的账号、分类和回收站范围。 */
function searchChips(query: string, filters: AdvancedFilterState, apply: AssistantProps["onSearch"]) {
  const semantic = filters.searchMode === "semantic";
  const terms = semantic ? (query ? [query] : []) : splitSearchTerms(query);
  const chips = terms.map((term, index) => ({
    label: semantic ? `语义搜索 · ${term}` : term,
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

/** 图标、浮窗和侧栏共享页面内会话，审批和邮件详情通过收件箱的既有入口处理。 */
export function MailAssistant(props: AssistantProps) {
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [maximized, setMaximized] = useState(false);
  const [launcherPosition, setLauncherPosition] = useState<AssistantPosition | null>(null);
  const [windowPosition, setWindowPosition] = useState<AssistantPosition | null>(null);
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
  const panelRef = useRef<HTMLDialogElement>(null);
  const drag = useRef<{ pointerId: number; x: number; y: number; position: AssistantPosition; moved: boolean } | null>(null);
  const draggedLauncher = useRef(false);
  const { selected, filters, query, onSearch, obscured } = props;
  const movable = !obscured && (!open || (!pinned && !maximized));
  const movableRef = open ? panelRef : trigger;
  const setPosition = open ? setWindowPosition : setLauncherPosition;
  const windowAnchor = open && movable ? launcherPosition : null;

  useLayoutEffect(() => {
    const panel = panelRef.current;
    if (!panel || !open || obscured) return;
    const focused = document.activeElement;
    if (panel.open) panel.close();
    if (maximized) panel.showModal();
    else panel.show();
    if (focused instanceof HTMLElement && panel.contains(focused)) {
      focused.focus({ preventScroll: true });
    }
  }, [maximized, obscured, open]);

  useEffect(() => {
    if (open && !obscured && window.matchMedia(desktopAssistant).matches) {
      inputRef.current?.focus({ preventScroll: true });
    }
  }, [open, obscured]);

  useLayoutEffect(() => {
    drag.current = null;
    setDragging(false);
    const target = movableRef.current;
    if (!movable || !target) return;
    const desktop = window.matchMedia(desktopAssistant);
    const fitPosition = () => {
      if (open && !desktop.matches) {
        drag.current = null;
        setDragging(false);
        return;
      }
      if (drag.current?.moved) {
        drag.current.position = visiblePosition(target, drag.current.position);
      }
      setPosition((previous) => {
        const preferred = previous ?? windowAnchor;
        if (!preferred) return null;
        const fitted = visiblePosition(target, preferred);
        return previous && fitted.left === previous.left && fitted.top === previous.top ? previous : fitted;
      });
    };
    fitPosition();
    const observer = new ResizeObserver(fitPosition);
    observer.observe(target);
    window.addEventListener("resize", fitPosition);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", fitPosition);
    };
  }, [movable, movableRef, open, setPosition, windowAnchor]);

  /** 捕获主指针，使拖动可以连续越过图标或标题区域。 */
  function startDrag(event: PointerEvent<HTMLElement>) {
    const target = movableRef.current;
    if (!target || !movable || drag.current || !event.isPrimary || event.button !== 0) return;
    if (open && !window.matchMedia(desktopAssistant).matches) return;
    if (!open) draggedLauncher.current = false;
    drag.current = {
      pointerId: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      position: { left: target.offsetLeft, top: target.offsetTop },
      moved: false,
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  /** 越过阈值后从可见位置应用指针增量，贴边后反向拖动也会立即跟随。 */
  function moveDrag(event: PointerEvent<HTMLElement>) {
    const pointer = drag.current;
    const target = movableRef.current;
    if (!pointer || pointer.pointerId !== event.pointerId || !target) return;
    const deltaX = event.clientX - pointer.x;
    const deltaY = event.clientY - pointer.y;
    if (!pointer.moved) {
      if (Math.hypot(deltaX, deltaY) < dragThreshold) return;
      pointer.moved = true;
      if (!open) draggedLauncher.current = true;
      setDragging(true);
    }
    pointer.x = event.clientX;
    pointer.y = event.clientY;
    pointer.position = visiblePosition(target, {
      left: pointer.position.left + deltaX,
      top: pointer.position.top + deltaY,
    });
    setPosition(pointer.position);
  }

  /** 保留最后的拖动位置，短距离移动时只在图标内松手才视作点击。 */
  function endDrag(event: PointerEvent<HTMLElement>) {
    const pointer = drag.current;
    if (pointer?.pointerId !== event.pointerId) return;
    if (!open && !pointer.moved && event.type === "pointerup") {
      const bounds = event.currentTarget.getBoundingClientRect();
      draggedLauncher.current = event.clientX < bounds.left || event.clientX >= bounds.right
        || event.clientY < bounds.top || event.clientY >= bounds.bottom;
    }
    drag.current = null;
    setDragging(false);
  }

  /** 方向键移动当前图标或窗口，Home 恢复入口默认位置或窗口起点。 */
  function moveWithKeyboard(event: KeyboardEvent<HTMLButtonElement>) {
    const target = movableRef.current;
    if (!target) return;
    if (event.key === "Home") {
      event.preventDefault();
      setPosition(windowAnchor ? visiblePosition(target, windowAnchor) : null);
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
    const offset = offsets[event.key as keyof typeof offsets];
    setPosition(visiblePosition(target, { left: target.offsetLeft + offset.left, top: target.offsetTop + offset.top }));
  }

  /** 关闭时重置窗口尺寸和位置，最小化则保留布局及当前要求。 */
  function hideWindow(resetLayout: boolean) {
    if (resetLayout) {
      setMaximized(false);
      setPinned(false);
      setWindowPosition(null);
    }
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
    const validationError = assistantSearchError(parsed);
    if (validationError) {
      setNotice(validationError);
      return;
    }
    const next = { ...filters, searchMode: parsed.searchMode };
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
      aria-description="拖动图标或使用方向键移动，按 Home 复位。"
      aria-keyshortcuts="ArrowUp ArrowDown ArrowLeft ArrowRight Home"
      data-dragging={dragging}
      style={launcherPosition ? { ...launcherPosition, right: "auto", bottom: "auto" } : undefined}
      onPointerDown={startDrag} onPointerMove={moveDrag} onPointerUp={endDrag}
      onPointerCancel={endDrag} onLostPointerCapture={endDrag} onKeyDown={moveWithKeyboard}
      onClick={(event) => {
        if (event.detail > 0 && draggedLauncher.current) return;
        setOpen(true);
      }}
      className="assistant-launcher group fixed bottom-[max(1rem,env(safe-area-inset-bottom))] right-4 z-30 inline-grid size-12 cursor-grab touch-none select-none place-items-center rounded-full border border-primary/30 bg-primary text-primary-foreground shadow-lg shadow-primary/25 outline-offset-2 transition-colors hover:bg-primary/90 focus-visible:outline-primary data-[dragging=true]:cursor-grabbing">
      <Mail aria-hidden="true" className="pointer-events-none size-5 motion-safe:transition-transform motion-safe:group-active:scale-90" />
    </button>
  );

  const chips = searchChips(query, filters, onSearch);
  const searchTerms = filters.searchMode === "semantic"
    ? (query ? [query] : [])
    : splitSearchTerms(query);
  const floating = !maximized && !pinned;
  const movedStyle = floating && windowPosition ? ({
    "--assistant-left": `${windowPosition.left}px`,
    "--assistant-top": `${windowPosition.top}px`,
  } as CSSProperties) : undefined;
  const compactLayout = `inset-x-0 bottom-0 h-[max(20rem,50dvh)] max-h-[85dvh] w-full rounded-t-2xl md:rounded-2xl ${
    pinned ? "md:static md:z-auto md:h-full md:max-h-full md:w-80 md:shrink-0 md:shadow-lg xl:w-96"
      : `md:w-[50vw] md:max-h-[calc(100dvh_-_24px)] ${
        movedStyle ? "md:left-[var(--assistant-left)] md:top-[var(--assistant-top)] md:right-auto md:bottom-auto"
          : "md:left-auto md:right-4 md:bottom-4"
      }`
  }`;
  return (
    <dialog ref={panelRef} aria-label="邮件助手" data-dragging={dragging} style={movedStyle} onKeyDown={(event) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      event.preventDefault();
      hideWindow(true);
    }} onCancel={(event) => {
      event.preventDefault();
      hideWindow(true);
    }} className={`assistant-window group fixed z-30 m-0 hidden flex-col overflow-hidden border bg-card p-0 text-card-foreground shadow-2xl outline-none open:flex ${
      maximized ? "inset-3 h-[calc(100dvh_-_24px)] max-h-none w-[calc(100dvw_-_24px)] max-w-none rounded-2xl backdrop:bg-background/60" : compactLayout
    }`}>
      <header className="flex min-h-14 shrink-0 items-center gap-1 border-b border-border bg-accent/50 px-3 py-2 md:px-4">
        <div onPointerDown={startDrag} onPointerMove={moveDrag} onPointerUp={endDrag}
          onPointerCancel={endDrag} onLostPointerCapture={endDrag}
          className={`flex min-w-0 flex-1 items-center gap-2 ${floating ? "md:touch-none md:select-none" : ""} ${
            floating ? dragging ? "md:cursor-grabbing" : "md:cursor-grab" : ""
          }`}>
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/10 text-primary">
            <Mail aria-hidden="true" className="size-4" />
          </span>
          <h2 className="truncate text-base font-semibold">邮件助手</h2>
          {floating && <button type="button" aria-label="拖动邮件助手"
              aria-description="用方向键移动浮窗，按 Home 返回打开位置。"
              aria-keyshortcuts="ArrowUp ArrowDown ArrowLeft ArrowRight Home"
              title="拖动移动，方向键调整，Home 复位" onKeyDown={moveWithKeyboard}
              className={`${windowButton} hidden cursor-inherit group-data-[dragging=true]:bg-primary/10 md:inline-flex`}>
              <GripVertical aria-hidden="true" className="size-4" />
            </button>}
        </div>
        {props.hasDraft && <button type="button" onClick={props.onResumeDraft} className="shrink-0 rounded-lg px-1.5 py-2 text-xs text-primary outline-offset-2 hover:underline focus-visible:outline-primary">继续草稿</button>}
        {!maximized && <button type="button" onClick={() => setPinned(!pinned)} aria-label={pinned ? "切换为浮窗" : "固定到侧栏"} title={pinned ? "切换为浮窗" : "固定到侧栏"} className={`${windowButton} hidden md:inline-flex`}>
          {pinned ? <PanelRightClose aria-hidden="true" className="size-4" /> : <PanelRight aria-hidden="true" className="size-4" />}
        </button>}
        <button type="button" aria-label="最小化邮件助手" title="最小化邮件助手" onClick={() => hideWindow(false)} className={`${windowButton} inline-flex`}>
          <Minus aria-hidden="true" className="size-4" />
        </button>
        <button type="button" aria-label={maximized ? "还原邮件助手尺寸" : "最大化邮件助手"}
          title={maximized ? "还原邮件助手尺寸" : "最大化邮件助手"}
          onClick={() => setMaximized(!maximized)} className={`${windowButton} inline-flex`}>
          {maximized ? <Minimize2 aria-hidden="true" className="size-4" /> : <Maximize2 aria-hidden="true" className="size-4" />}
        </button>
        <button type="button" aria-label="关闭邮件助手" title="关闭邮件助手" onClick={() => hideWindow(true)} className={`${windowButton} inline-flex hover:bg-destructive/10 hover:text-destructive`}>
          <X aria-hidden="true" className="size-4" />
        </button>
      </header>
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-contain pb-[max(1rem,env(safe-area-inset-bottom))]">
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
                placeholder={mode === "search" ? "找 Alex 上周发来的报价邮件…" : "输入要求，或使用麦克风口述…"}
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
                            <HighlightedText text={snippet} terms={searchTerms} matchedTerm={excerpt?.matched_term} />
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
    </dialog>
  );
}
