"use client";

import { useEffect } from "react";

import { apiClient } from "@/lib/api-client";

/** 页面间共享登录和工作区选择，清除其他标签页切换前的页面状态。 */
export function SessionWatcher() {
  useEffect(() => apiClient.watchBrowserSession(), []);
  return null;
}
