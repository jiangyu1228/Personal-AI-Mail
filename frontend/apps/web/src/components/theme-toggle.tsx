"use client";

import { useEffect, useState } from "react";
import { Moon, Sun } from "lucide-react";

const THEME_STORAGE_KEY = "mailos_theme";

export function ThemeToggle(props: { showLabel?: boolean; className?: string }) {
  const { showLabel = false, className = "" } = props;
  const [dark, setDark] = useState(false);
  const [mounted, setMounted] = useState(false);

  useEffect(() => {
    setMounted(true);
    setDark(document.documentElement.classList.contains("dark"));
  }, []);

  function toggleTheme() {
    const nextDark = !dark;
    setDark(nextDark);
    document.documentElement.classList.toggle("dark", nextDark);
    try {
      window.localStorage.setItem(
        THEME_STORAGE_KEY,
        nextDark ? "dark" : "light"
      );
    } catch {
      // 忽略隐私模式下 localStorage 写入异常
    }
  }

  return (
    <button
      type="button"
      onClick={toggleTheme}
      title={dark ? "切换为晨雾冰晶浅色模式" : "切换为极光暗夜深色模式"}
      aria-label={dark ? "切换为浅色模式" : "切换为深色模式"}
      className={`glass-subcard inline-flex items-center justify-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs font-medium text-foreground transition-all hover:brightness-105 active:scale-95 ${className}`}
    >
      {mounted && dark ? (
        <>
          <Sun className="h-3.5 w-3.5 text-amber-300" />
          {showLabel && <span>晨雾浅色</span>}
        </>
      ) : (
        <>
          <Moon className="h-3.5 w-3.5 text-indigo-600 dark:text-indigo-300" />
          {showLabel && <span>极光暗夜</span>}
        </>
      )}
    </button>
  );
}
