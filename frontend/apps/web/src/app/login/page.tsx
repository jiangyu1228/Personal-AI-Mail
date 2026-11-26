"use client";

import { FormEvent, useState } from "react";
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
import { apiClient } from "@/lib/api-client";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setLoading(true);
    try {
      await apiClient.login(email, password);
      router.replace("/");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "登录失败，请检查账号密码");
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
            使用管理员邮箱与密码登录你的个人工作区
          </CardDescription>
        </CardHeader>
        <CardContent>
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
                autoComplete="current-password"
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
              {loading ? "正在登录…" : "登录"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </main>
  );
}
