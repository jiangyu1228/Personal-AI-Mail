# Personal AI Mail OS — Web Frontend

基于 Next.js (App Router) + TypeScript + Tailwind CSS + shadcn/ui 构建的响应式统一收件箱应用。

## 本地运行与验证

```powershell
cd frontend/apps/web

# 安装依赖
npm.cmd install

# 启动开发服务器 (http://localhost:3000)
npm.cmd run dev

# 类型检查
npm.cmd run typecheck

# 单元测试
npm.cmd test

# 生产构建验证
npm.cmd run build
```

默认连接后端地址为 `http://localhost:8000`，可通过环境变量 `NEXT_PUBLIC_API_BASE_URL` 自定义。
