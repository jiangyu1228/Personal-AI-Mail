"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowLeft,
  Plus,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
} from "lucide-react";

import { ThemeToggle } from "@/components/theme-toggle";
import { UserMenu } from "@/components/user-menu";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  apiClient,
  type AIFilterRuleItem,
  type AIRuleType,
} from "@/lib/api-client";

const RULE_TYPE_META: Record<
  AIRuleType,
  { label: string; placeholder: string; hint: string }
> = {
  keyword_block: {
    label: "关键词拦截",
    placeholder: "例如：验证码、动态密码、工资单",
    hint: "匹配邮件主题或纯文本正文（忽略大小写）",
  },
  domain_blacklist: {
    label: "域名黑名单",
    placeholder: "例如：cmbchina.com",
    hint: "匹配发件人邮箱主域名及其所有子域名",
  },
  sender_blacklist: {
    label: "发件人黑名单",
    placeholder: "例如：hr@company.com",
    hint: "含 @ 时精确匹配发件人邮箱，否则按子串匹配",
  },
};

export default function AIRulesSettingsPage() {
  const router = useRouter();
  const [rules, setRules] = useState<AIFilterRuleItem[]>([]);
  const [formOpen, setFormOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [ruleType, setRuleType] = useState<AIRuleType>("keyword_block");
  const [pattern, setPattern] = useState("");
  const [description, setDescription] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [batchRunning, setBatchRunning] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadRules = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiClient.listAIRules();
      setRules(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 AI 拦截规则失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!apiClient.session.getAccessToken()) {
      router.replace("/login");
      return;
    }
    void loadRules();
  }, [router, loadRules]);

  async function handleCreate(e: FormEvent) {
    e.preventDefault();
    if (!pattern.trim()) return;
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      const created = await apiClient.createAIRule({
        rule_type: ruleType,
        pattern: pattern.trim(),
        description: description.trim() || undefined,
        is_enabled: true,
      });
      setRules((prev) => [...prev, created]);
      setPattern("");
      setFormOpen(false);
      setDescription("");
      setNotice("拦截规则已添加，将对后续新邮件和手动重新分析生效。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "新增规则失败");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleToggle(rule: AIFilterRuleItem) {
    setError(null);
    try {
      const updated = await apiClient.updateAIRule(rule.id, {
        is_enabled: !rule.is_enabled,
      });
      setRules((prev) => prev.map((r) => (r.id === rule.id ? updated : r)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新规则状态失败");
    }
  }

  async function handleDelete(ruleId: string) {
    setError(null);
    try {
      await apiClient.deleteAIRule(ruleId);
      setRules((prev) => prev.filter((r) => r.id !== ruleId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除规则失败");
    }
  }

  async function handleImportDefaults() {
    setImporting(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiClient.importDefaultAIRules();
      await loadRules();
      setNotice(
        res.created_count > 0
          ? `已导入 ${res.created_count} 条推荐默认安全规则（当前共 ${res.total_rules} 条）。`
          : "推荐默认规则均已存在，无需重复导入。"
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "导入推荐规则失败");
    } finally {
      setImporting(false);
    }
  }

  async function handleAnalyzePending(includeFailed: boolean) {
    setBatchRunning(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiClient.analyzePendingMessages({
        includeFailed,
        limit: 50,
        background: true,
      });
      setNotice(
        res.queued_count > 0
          ? `已将 ${res.queued_count} 封邮件加入后台 AI 分析队列，稍后返回收件箱即可查看结果。`
          : "当前工作区没有待分析的邮件。"
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "触发批量分析失败");
    } finally {
      setBatchRunning(false);
    }
  }

  const currentMeta = RULE_TYPE_META[ruleType];

  return (
    <div className="min-h-screen p-4 sm:p-6">
      <div className="mx-auto max-w-4xl space-y-5">
        <header className="glass-island flex flex-wrap items-center justify-between gap-3 rounded-2xl px-4 py-3 sm:px-5">
          <div className="flex items-center gap-3">
            <Link href="/">
              <Button variant="outline" size="sm">
                <ArrowLeft className="h-4 w-4" />
                返回收件箱
              </Button>
            </Link>
            <div>
              <h1 className="text-base font-semibold leading-none">
                AI 敏感拦截规则设置
              </h1>
              <p className="mt-1 text-xs text-muted-foreground">
                命中规则的邮件将在本地直接拦截，严禁发送正文或主题到云端大模型
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <ThemeToggle showLabel />
            <UserMenu />
          </div>
        </header>

        <main className="space-y-5">
          {notice && (
            <div className="glass-alert-ok rounded-2xl px-4 py-2.5 text-xs backdrop-blur-md">
              {notice}
            </div>
          )}
          {error && (
            <div
              role="alert"
              className="glass-alert-err rounded-2xl px-4 py-2.5 text-xs backdrop-blur-md"
            >
              {error}
            </div>
          )}

        {renderRuleList()}
        {/* 快捷操作区 */}
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <ShieldCheck className="h-4 w-4 text-primary" />
              隐私保护与批量整理
            </CardTitle>
            <CardDescription>
              云端模型参数由服务端 .env 统一管理；规则变更仅影响后续新邮件与手动重新分析，不会自动消耗历史邮件额度。
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={importing}
              onClick={() => void handleImportDefaults()}
            >
              <ShieldAlert className="h-4 w-4" />
              {importing ? "导入中…" : "一键导入推荐默认规则"}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              disabled={batchRunning}
              onClick={() => void handleAnalyzePending(false)}
            >
              <Sparkles className="h-4 w-4" />
              {batchRunning ? "提交中…" : "批量分析未处理邮件"}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              disabled={batchRunning}
              onClick={() => void handleAnalyzePending(true)}
            >
              补跑失败邮件
            </Button>
          </CardContent>
        </Card>

        </main>
      </div>
    </div>
  );
  /** 将新增入口和规则清单放在同一区域，展开时保留当前输入。 */
  function renderRuleList() {
    const ruleForm = (
          <div hidden={!formOpen} id="rule-editor" className="mb-4 rounded-xl border bg-background p-4">
            <form onSubmit={handleCreate} className="grid gap-4 sm:grid-cols-12">
              <div className="space-y-1.5 sm:col-span-3">
                <Label htmlFor="rule-type">规则类型</Label>
                <select
                  id="rule-type"
                  value={ruleType}
                  onChange={(e) => setRuleType(e.target.value as AIRuleType)}
                  className="flex h-9 w-full rounded-xl border border-border/80 bg-white/65 px-3 py-1 text-sm shadow-sm backdrop-blur-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring dark:border-white/15 dark:bg-slate-900/55"
                >
                  <option value="keyword_block">关键词拦截</option>
                  <option value="domain_blacklist">域名黑名单</option>
                  <option value="sender_blacklist">发件人黑名单</option>
                </select>
              </div>
              <div className="space-y-1.5 sm:col-span-5">
                <Label htmlFor="rule-pattern">匹配内容</Label>
                <Input
                  id="rule-pattern"
                  aria-describedby="rule-pattern-hint"
                  value={pattern}
                  onChange={(e) => setPattern(e.target.value)}
                  placeholder={currentMeta.placeholder}
                  required
                />
                <p id="rule-pattern-hint" className="text-xs text-muted-foreground">{currentMeta.hint}</p>
              </div>
              <div className="space-y-1.5 sm:col-span-4">
                <Label htmlFor="rule-desc">备注（可选）</Label>
                <Input
                  id="rule-desc"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="用途说明"
                />
              </div>
              <div className="sm:col-span-12 flex justify-end">
                <Button type="submit" size="sm" disabled={submitting}>
                  <Plus className="h-4 w-4" />
                  {submitting ? "保存中…" : "添加规则"}
                </Button>
              </div>
            </form>
          </div>
    );
    return (
        <Card>
          <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0">
            <CardTitle className="text-base">
              已配置拦截规则（{rules.length} 条）
            </CardTitle>
            <Button size="sm" aria-expanded={formOpen} aria-controls="rule-editor" onClick={() => setFormOpen(!formOpen)}>
              {formOpen ? "收起规则表单" : "新增规则"}
            </Button>
          </CardHeader>
          <CardContent>
            {ruleForm}
            {loading ? (
              <p className="py-6 text-center text-sm text-muted-foreground">
                正在加载规则列表…
              </p>
            ) : rules.length === 0 ? (
              <div className="py-8 text-center space-y-2 text-sm text-muted-foreground">
                <p>尚未配置任何敏感拦截规则</p>
                <p className="text-xs">
                  可新增自己的匹配条件，也可在「隐私保护与批量整理」中导入推荐规则。
                </p>
              </div>
            ) : (
              <div className="divide-y">
                {rules.map((rule) => {
                  const meta =
                    RULE_TYPE_META[rule.rule_type as AIRuleType]?.label ||
                    rule.rule_type;
                  return (
                    <div
                      key={rule.id}
                      className="grid gap-3 border-t py-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center"
                    >
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs text-muted-foreground">{meta}</span>
                          <span className="break-all text-sm font-semibold">
                            {rule.pattern}
                          </span>
                          <Badge
                            variant={rule.is_enabled ? "success" : "secondary"}
                          >
                            {rule.is_enabled ? "已启用" : "已停用"}
                          </Badge>
                        </div>
                        {rule.description && (
                          <p className="text-xs text-muted-foreground">
                            {rule.description}
                          </p>
                        )}
                      </div>

                      <div className="flex items-center gap-2">
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => void handleToggle(rule)}
                        >
                          {rule.is_enabled ? "停用" : "启用"}
                        </Button>
                        <Button
                          size="icon"
                          variant="ghost"
                          className="text-muted-foreground hover:text-red-600"
                          aria-label="删除规则"
                          onClick={() => void handleDelete(rule.id)}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </CardContent>
        </Card>
    );
  }
}
