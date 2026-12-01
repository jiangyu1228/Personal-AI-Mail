"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { Menu, Search, SlidersHorizontal, X } from "lucide-react";

import { DictationControl } from "./dictation-control";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { MailSearchScope, MailSortBy } from "@/lib/api-client";
import { buildHighlightSegments } from "@/lib/format";

/**
 * 渲染带安全关键词高亮的文本片段（兼顾浅色与暗夜玻璃主题对比度）。
 */
export function HighlightedText({
  text,
  terms,
}: {
  text: string;
  terms: string[];
}) {
  if (!text || terms.length === 0) {
    return <>{text}</>;
  }
  const segments = buildHighlightSegments(text, terms);
  return (
    <>
      {segments.map((seg, idx) =>
        seg.matched ? (
          <mark
            key={`${idx}-${seg.text}`}
            className="rounded bg-amber-300/70 px-0.5 text-foreground dark:bg-amber-400/35 dark:text-amber-100"
          >
            {seg.text}
          </mark>
        ) : (
          <span key={`${idx}-${seg.text}`}>{seg.text}</span>
        )
      )}
    </>
  );
}

export interface AdvancedFilterState {
  searchScope: MailSearchScope;
  sender: string;
  hasAttachment: "any" | "yes" | "no";
  dateFrom: string;
  dateTo: string;
  sortBy: MailSortBy;
}

export const DEFAULT_ADVANCED_FILTERS: AdvancedFilterState = {
  searchScope: "all",
  sender: "",
  hasAttachment: "any",
  dateFrom: "",
  dateTo: "",
  sortBy: "received_at_desc",
};

export function countActiveAdvancedFilters(f: AdvancedFilterState): number {
  let count = 0;
  if (f.searchScope !== "all") count += 1;
  if (f.sender.trim()) count += 1;
  if (f.hasAttachment !== "any") count += 1;
  if (f.dateFrom) count += 1;
  if (f.dateTo) count += 1;
  if (f.sortBy !== "received_at_desc") count += 1;
  return count;
}

/**
 * 收件箱高效检索与高级筛选栏：支持 Ctrl+K / `/` 快捷聚焦、多词联合检索与可折叠筛选抽屉。
 */
export function AdvancedSearchPanel({
  searchInput,
  onSearchInputChange,
  appliedQuery,
  filters,
  onFiltersChange,
  onSubmit,
  onResetAll,
  onOpenMobileMenu,
}: {
  searchInput: string;
  onSearchInputChange: (val: string) => void;
  appliedQuery: string;
  filters: AdvancedFilterState;
  onFiltersChange: (next: AdvancedFilterState) => void;
  onSubmit: (e: FormEvent) => void;
  onResetAll: () => void;
  onOpenMobileMenu: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const activeFilterCount = countActiveAdvancedFilters(filters);
  const hasAnyActive = Boolean(appliedQuery.trim()) || activeFilterCount > 0;

  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        inputRef.current?.focus();
        inputRef.current?.select();
        return;
      }
      if (e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const target = e.target as HTMLElement | null;
        const tag = target?.tagName?.toLowerCase();
        if (
          tag === "input" ||
          tag === "textarea" ||
          tag === "select" ||
          target?.isContentEditable
        ) {
          return;
        }
        e.preventDefault();
        inputRef.current?.focus();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  return (
    <div className="space-y-2">
      <form onSubmit={onSubmit} className="flex items-center gap-1.5">
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="h-8 w-8 shrink-0 md:hidden"
          onClick={onOpenMobileMenu}
          aria-label="打开导航菜单"
        >
          <Menu className="h-4 w-4" />
        </Button>

        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
          <Input
            ref={inputRef}
            value={searchInput}
            onChange={(e) => onSearchInputChange(e.target.value)}
            placeholder="多词空格搜索（主题/发件人/正文/AI摘要）…"
            className="pl-8 pr-14 text-xs"
            aria-label="搜索邮件"
          />
          <kbd className="pointer-events-none absolute right-2 top-2 hidden rounded border border-border/70 bg-muted/60 px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground sm:inline-block">
            Ctrl K
          </kbd>
        </div>

        <Button
          type="button"
          variant={expanded || activeFilterCount > 0 ? "default" : "outline"}
          size="sm"
          className="shrink-0 px-2.5"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
          title="展开或折叠高级筛选"
        >
          <SlidersHorizontal className="h-3.5 w-3.5" />
          {activeFilterCount > 0 && (
            <span className="ml-1 text-[11px]">{activeFilterCount}</span>
          )}
        </Button>

        <Button type="submit" variant="secondary" size="sm" className="shrink-0">
          搜索
        </Button>
      </form>
      <DictationControl targetRef={inputRef} value={searchInput} onChange={onSearchInputChange} />

      {hasAnyActive && (
        <div className="flex flex-wrap items-center justify-between gap-1.5 px-0.5 text-[11px]">
          <div className="flex flex-wrap items-center gap-1">
            {appliedQuery.trim() && (
              <Badge variant="outline">关键词: {appliedQuery.trim()}</Badge>
            )}
            {filters.searchScope !== "all" && (
              <Badge variant="outline">范围: {filters.searchScope}</Badge>
            )}
            {filters.sender.trim() && (
              <Badge variant="outline">发件人: {filters.sender.trim()}</Badge>
            )}
            {filters.hasAttachment !== "any" && (
              <Badge variant="outline">
                {filters.hasAttachment === "yes" ? "仅有附件" : "无附件"}
              </Badge>
            )}
            {(filters.dateFrom || filters.dateTo) && (
              <Badge variant="outline">
                {filters.dateFrom || "不限"} ~ {filters.dateTo || "不限"}
              </Badge>
            )}
          </div>
          <button
            type="button"
            onClick={onResetAll}
            className="inline-flex items-center gap-0.5 text-primary hover:underline"
          >
            <X className="h-3 w-3" />
            清空筛选
          </button>
        </div>
      )}

      {expanded && (
        <div className="glass-subcard space-y-2.5 rounded-xl p-3 text-xs">
          <div className="grid grid-cols-2 gap-2">
            <label className="space-y-1">
              <span className="text-[11px] text-muted-foreground">检索范围</span>
              <select
                value={filters.searchScope}
                onChange={(e) =>
                  onFiltersChange({
                    ...filters,
                    searchScope: e.target.value as MailSearchScope,
                  })
                }
                className="h-8 w-full rounded-lg border border-input bg-background/70 px-2 text-xs"
              >
                <option value="all">全部（含 AI 摘要）</option>
                <option value="subject">仅主题</option>
                <option value="sender">仅发件人</option>
                <option value="body">仅正文</option>
                <option value="ai">仅 AI 摘要</option>
              </select>
            </label>

            <label className="space-y-1">
              <span className="text-[11px] text-muted-foreground">排序方式</span>
              <select
                value={filters.sortBy}
                onChange={(e) =>
                  onFiltersChange({
                    ...filters,
                    sortBy: e.target.value as MailSortBy,
                  })
                }
                className="h-8 w-full rounded-lg border border-input bg-background/70 px-2 text-xs"
              >
                <option value="received_at_desc">时间由近到远</option>
                <option value="received_at_asc">时间由远到近</option>
              </select>
            </label>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <label className="space-y-1">
              <span className="text-[11px] text-muted-foreground">发件人过滤</span>
              <Input
                value={filters.sender}
                onChange={(e) =>
                  onFiltersChange({ ...filters, sender: e.target.value })
                }
                placeholder="邮箱或姓名片段"
                className="h-8 text-xs"
              />
            </label>

            <label className="space-y-1">
              <span className="text-[11px] text-muted-foreground">附件筛选</span>
              <select
                value={filters.hasAttachment}
                onChange={(e) =>
                  onFiltersChange({
                    ...filters,
                    hasAttachment: e.target.value as "any" | "yes" | "no",
                  })
                }
                className="h-8 w-full rounded-lg border border-input bg-background/70 px-2 text-xs"
              >
                <option value="any">不限</option>
                <option value="yes">仅有附件</option>
                <option value="no">无附件</option>
              </select>
            </label>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <label className="space-y-1">
              <span className="text-[11px] text-muted-foreground">开始日期</span>
              <Input
                type="date"
                value={filters.dateFrom}
                onChange={(e) =>
                  onFiltersChange({ ...filters, dateFrom: e.target.value })
                }
                className="h-8 text-xs"
              />
            </label>

            <label className="space-y-1">
              <span className="text-[11px] text-muted-foreground">结束日期</span>
              <Input
                type="date"
                value={filters.dateTo}
                onChange={(e) =>
                  onFiltersChange({ ...filters, dateTo: e.target.value })
                }
                className="h-8 text-xs"
              />
            </label>
          </div>
        </div>
      )}
    </div>
  );
}
