"use client";

import { type FormEvent, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Lock, Mail } from "lucide-react";

import { ThemeToggle } from "@/components/theme-toggle";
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
import { ApiClientError, apiClient } from "@/lib/api-client";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [registrationEnabled, setRegistrationEnabled] = useState(false);
  const [registering, setRegistering] = useState(false);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void apiClient.getAuthCapabilities(controller.signal).then((capabilities) => {
      setRegistrationEnabled(capabilities.self_register_enabled === true);
    }).catch(() => {});
    return () => controller.abort();
  }, []);

  /** 切换表单时清除前一模式的密码和错误。 */
  function selectMode(next: boolean) {
    if (registering === next) return;
    setRegistering(next);
    setPassword("");
    setErrorMsg(null);
  }

  /** 按当前模式登录或注册，注册成功直接进入专属工作区。 */
  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setLoading(true);
    try {
      if (registering) {
        if (Array.from(password).length < 8 || new TextEncoder().encode(password).length > 72) {
          setErrorMsg("密码至少 8 个字符，且 UTF-8 编码最多 72 字节");
          return;
        }
        await apiClient.register(email, password);
      } else {
        await apiClient.login(email, password);
      }
      router.replace("/");
    } catch (err) {
      if (err instanceof ApiClientError && err.code === "registration_login_required") {
        selectMode(false);
      }
      setErrorMsg(err instanceof Error ? err.message : registering ? "注册失败" : "登录失败，请检查账号密码");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="relative flex min-h-screen items-center justify-center p-4">
      <div className="fixed right-4 top-4 z-20">
        <ThemeToggle showLabel />
      </div>
      <Card className="w-full max-w-md">
        <CardHeader className="space-y-2.5 text-center">
          <div className="btn-primary-glow mx-auto flex h-12 w-12 items-center justify-center rounded-2xl text-white">
            <Mail className="h-6 w-6" />
          </div>
          <CardTitle className="text-xl tracking-tight">
            Personal AI Mail OS
          </CardTitle>
          <CardDescription>
            {registering ? "注册后即可进入自己的工作区" : "使用邮箱与密码登录你的工作区"}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {registrationEnabled && (
            <div role="group" aria-label="登录或注册" className="mb-4 flex gap-2">
              <Button type="button" variant={registering ? "ghost" : "outline"} aria-pressed={!registering} disabled={loading} onClick={() => selectMode(false)}>
                登录
              </Button>
              <Button type="button" variant={registering ? "outline" : "ghost"} aria-pressed={registering} disabled={loading} onClick={() => selectMode(true)}>
                注册新账号
              </Button>
            </div>
          )}
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="space-y-2">
              <Label htmlFor="login-email">登录邮箱</Label>
              <Input
                id="login-email"
                type="email"
                placeholder="owner@example.com"
                autoComplete="username"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="login-password">密码</Label>
              <Input
                id="login-password"
                type="password"
                placeholder="请输入登录密码"
                autoComplete={registering ? "new-password" : "current-password"}
                minLength={registering ? 8 : undefined}
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>

            {errorMsg && (
              <div
                role="alert"
                className="glass-alert-err rounded-xl px-3.5 py-2.5 text-xs"
              >
                {errorMsg}
              </div>
            )}

            <Button type="submit" className="w-full" disabled={loading}>
              <Lock className="h-4 w-4" />
              {registering ? (loading ? "正在注册…" : "注册") : (loading ? "正在登录…" : "登录")}
            </Button>
          </form>
        </CardContent>
      </Card>
    </main>
  );
}
