import type { Metadata } from "next";
import { SessionWatcher } from "@/components/session-watcher";
import "./globals.css";

export const metadata: Metadata = {
  title: "Personal AI Mail OS",
  description: "个人智能收件箱与多邮箱（QQ / Gmail）安全整理助手",
};

const THEME_INIT_SCRIPT = `
(function() {
  try {
    var saved = localStorage.getItem('mailos_theme');
    var prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    if (saved === 'dark' || (!saved && prefersDark)) {
      document.documentElement.classList.add('dark');
    } else {
      document.documentElement.classList.remove('dark');
    }
  } catch (e) {}
})();
`;

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body className="relative min-h-screen bg-background text-foreground">
        <SessionWatcher />
        {/* 全局弥散极光环境背景层 */}
        <div
          aria-hidden="true"
          className="glass-canvas-bg pointer-events-none fixed inset-0 -z-10 overflow-hidden"
        >
          <div className="glass-orb-1 absolute -left-24 -top-24 h-96 w-96 rounded-full blur-3xl" />
          <div className="glass-orb-2 absolute -bottom-28 right-8 h-[28rem] w-[28rem] rounded-full blur-3xl" />
          <div className="glass-orb-3 absolute left-1/3 top-1/4 h-80 w-80 rounded-full blur-3xl" />
        </div>
        {children}
      </body>
    </html>
  );
}
