"use client";

import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { ChevronDown, KeyRound, LogOut, UserRound } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { apiClient, type UserProfile } from "@/lib/api-client";

/** 显示当前身份和工作区；未外部传入 profile 时自动拉取，切工作区须经服务端成员验权。 */
export function UserMenu({ profile: externalProfile, onLogout }: {
  profile?: UserProfile | null;
  onLogout?: () => void;
} = {}) {
  const fieldPrefix = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const [loadedProfile, setLoadedProfile] = useState<UserProfile | null>(null);
  const [switching, setSwitching] = useState(false);
  const [switchError, setSwitchError] = useState("");
  const [saving, setSaving] = useState(false);
  const [passwordError, setPasswordError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (externalProfile !== undefined) return;
    if (!apiClient.session.getAccessToken()) return;
    const controller = new AbortController();
    void apiClient.getMe(controller.signal).then((me) => {
      if (!controller.signal.aborted) setLoadedProfile(me);
    }).catch(() => {});
    return () => controller.abort();
  }, [externalProfile]);

  const profile = externalProfile !== undefined ? externalProfile : loadedProfile;
  const workspaces = profile?.workspaces ?? [];
  const selectedId = apiClient.session.getWorkspaceId();
  const workspace = selectedId
    ? workspaces.find(({ id }) => id === selectedId)
    : workspaces[0];

  function handleLogoutClick() {
    if (onLogout) {
      onLogout();
      return;
    }
    apiClient.logout();
    window.location.replace("/login");
  }

  /** 保留当前视图直到目标工作区通过验权。 */
  async function switchWorkspace(workspaceId: string) {
    if (!workspaceId || switching || workspaceId === selectedId) return;
    setSwitching(true);
    setSwitchError("");
    try {
      await apiClient.selectWorkspace(workspaceId);
    } catch (error) {
      setSwitchError(error instanceof Error ? error.message : "切换工作区失败");
      setSwitching(false);
    }
  }

  /** 在弹窗中校验确认密码，改密成功后清空表单。 */
  async function submitPassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const oldPassword = String(values.get("old-password"));
    const newPassword = String(values.get("new-password"));
    if (newPassword !== values.get("confirm-password")) {
      setPasswordError("两次输入的新密码不一致");
      return;
    }
    if (Array.from(newPassword).length < 8 || new TextEncoder().encode(newPassword).length > 72) {
      setPasswordError("新密码至少 8 个字符，且 UTF-8 编码最多 72 字节");
      return;
    }
    setPasswordError("");
    setSaving(true);
    try {
      await apiClient.changePassword(oldPassword, newPassword);
      form.reset();
      dialog.current?.close();
      setNotice("密码已更新");
    } catch (error) {
      setPasswordError(error instanceof Error ? error.message : "修改密码失败");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex min-w-0 items-center gap-2">
      {notice && <span role="status" className="text-xs text-muted-foreground">{notice}</span>}
      <details className="relative z-30 min-w-0">
        <summary
          className="glass-subcard flex cursor-pointer list-none items-center gap-2 rounded-xl px-3 py-1.5 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden"
          aria-label="用户菜单"
        >
          <UserRound aria-hidden="true" className="h-4 w-4 shrink-0" />
          {workspace && (
            <span className="hidden max-w-28 truncate rounded-md bg-primary/10 px-1.5 py-0.5 text-[11px] font-medium text-primary sm:inline-block">
              {workspace.name}
            </span>
          )}
          <span className="max-w-40 truncate sm:max-w-56">{profile?.email || "用户"}</span>
          <ChevronDown aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
        </summary>
        <div className="glass-dialog absolute right-0 mt-2 w-64 max-w-[calc(100vw-1rem)] space-y-3 rounded-xl p-3">
          {profile && <p className="break-all text-sm font-medium">{profile.email}</p>}
          {workspaces.length > 1 || (workspaces.length > 0 && !workspace) ? (
            <div className="space-y-1.5">
              <Label htmlFor={`${fieldPrefix}-workspace`}>工作区</Label>
              <select
                id={`${fieldPrefix}-workspace`}
                className="glass-subcard w-full rounded-lg px-2 py-1.5 text-sm focus-visible:ring-2 focus-visible:ring-ring"
                value={workspace?.id ?? ""}
                disabled={switching}
                onChange={(event) => void switchWorkspace(event.target.value)}
              >
                {!workspace && <option value="" disabled>选择工作区</option>}
                {workspaces.map(({ id, name }) => <option value={id} key={id}>{name}</option>)}
              </select>
              {switching && <p role="status" className="text-xs">正在切换工作区…</p>}
              {switchError && <p role="alert" className="glass-alert-err rounded-lg p-2 text-xs">{switchError}</p>}
            </div>
          ) : (
            <p className="truncate text-xs text-muted-foreground">
              {workspace?.name ?? (profile ? "未分配工作区" : "正在读取工作区")}
            </p>
          )}
          <div className="space-y-1">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="w-full justify-start"
              disabled={!profile || switching}
              onClick={() => {
                setNotice("");
                dialog.current?.showModal();
              }}
            >
              <KeyRound aria-hidden="true" className="h-4 w-4" />
              修改密码
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="w-full justify-start"
              disabled={switching}
              onClick={handleLogoutClick}
            >
              <LogOut aria-hidden="true" className="h-4 w-4" />
              退出登录
            </Button>
          </div>
        </div>
      </details>
      <dialog
        ref={dialog}
        className="glass-dialog fixed inset-0 m-auto w-[calc(100%-2rem)] max-w-sm rounded-2xl p-5 text-foreground backdrop:bg-slate-950/50"
        aria-labelledby={`${fieldPrefix}-password-title`}
        onCancel={(event) => {
          if (saving) event.preventDefault();
        }}
        onClose={() => {
          dialog.current?.querySelector("form")?.reset();
          setPasswordError("");
        }}
      >
        <h2 id={`${fieldPrefix}-password-title`} className="text-base font-semibold">修改密码</h2>
        <form className="mt-4 space-y-3" onSubmit={submitPassword}>
          <div className="space-y-1.5">
            <Label htmlFor={`${fieldPrefix}-old-password`}>当前密码</Label>
            <Input id={`${fieldPrefix}-old-password`} name="old-password" type="password" autoComplete="current-password" required />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={`${fieldPrefix}-new-password`}>新密码</Label>
            <Input id={`${fieldPrefix}-new-password`} name="new-password" type="password" autoComplete="new-password" required minLength={8} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={`${fieldPrefix}-confirm-password`}>确认新密码</Label>
            <Input id={`${fieldPrefix}-confirm-password`} name="confirm-password" type="password" autoComplete="new-password" required />
          </div>
          {passwordError && <p role="alert" className="glass-alert-err rounded-lg p-2 text-xs">{passwordError}</p>}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" disabled={saving} onClick={() => dialog.current?.close()}>取消</Button>
            <Button type="submit" disabled={saving}>{saving ? "正在保存…" : "保存密码"}</Button>
          </div>
        </form>
      </dialog>
    </div>
  );
}
