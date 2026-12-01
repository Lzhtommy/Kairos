import { Routes, Route, Navigate } from "react-router-dom"
import type { ReactNode } from "react"
import { AppShell } from "@/components/layout/app-shell"
import { LandingPage } from "@/pages/landing-page"
import { ScreenerPage } from "@/pages/screener-page"
import { WatchlistPage } from "@/pages/watchlist-page"
import { SectorPage } from "@/pages/sector-page"
import { NewsPage } from "@/pages/news-page"
import { DataPage } from "@/pages/data-page"
import { ResearchPage } from "@/pages/research-page"
import { ResearchDetailPage } from "@/pages/research-detail-page"
import { StrategyBuilderPage } from "@/pages/strategy-builder-page"
import { BacktestPage } from "@/pages/backtest-page"
import { AgentPage } from "@/pages/agent-page"
import { SettingsPage } from "@/pages/settings-page"
import { AdminUsersPage } from "@/pages/admin-users-page"
import { LoginPage } from "@/pages/login-page"
import { useAuth } from "@/lib/auth"

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth()
  if (loading) {
    return (
      <div className="flex min-h-[100dvh] items-center justify-center text-sm text-muted-foreground">
        加载中…
      </div>
    )
  }
  if (!user) return <Navigate to="/login" replace />
  return <AppShell>{children}</AppShell>
}

function RequireAdmin({ children }: { children: ReactNode }) {
  const { user } = useAuth()
  if (user && !user.is_admin) return <Navigate to="/app" replace />
  return <>{children}</>
}

function App() {
  return (
    <Routes>
      <Route path="/" element={<LandingPage />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/app" element={<Navigate to="/app/screener" replace />} />
      <Route path="/app/screener" element={<RequireAuth><ScreenerPage /></RequireAuth>} />
      <Route
        path="/app/watchlist"
        element={<RequireAuth><RequireAdmin><WatchlistPage /></RequireAdmin></RequireAuth>}
      />
      <Route path="/app/sector" element={<RequireAuth><SectorPage /></RequireAuth>} />
      <Route path="/app/news" element={<RequireAuth><NewsPage /></RequireAuth>} />
      <Route path="/app/data" element={<RequireAuth><DataPage /></RequireAuth>} />
      <Route path="/app/data/:code" element={<RequireAuth><DataPage /></RequireAuth>} />
      <Route path="/app/research" element={<RequireAuth><ResearchPage /></RequireAuth>} />
      <Route path="/app/research/:id" element={<RequireAuth><ResearchDetailPage /></RequireAuth>} />
      <Route path="/app/strategy" element={<RequireAuth><StrategyBuilderPage /></RequireAuth>} />
      <Route path="/app/backtest" element={<RequireAuth><BacktestPage /></RequireAuth>} />
      <Route path="/app/agent" element={<RequireAuth><RequireAdmin><AgentPage /></RequireAdmin></RequireAuth>} />
      {/* 模拟盘暂时隐藏（页面与后端结算保留），旧链接回落到选股 */}
      <Route path="/app/paper" element={<Navigate to="/app/screener" replace />} />
      <Route path="/app/settings" element={<RequireAuth><SettingsPage /></RequireAuth>} />
      {/* 邀请码已并入用户管理页的分栏，旧链接跳过去 */}
      <Route path="/app/invites" element={<Navigate to="/app/users?tab=invites" replace />} />
      <Route
        path="/app/users"
        element={<RequireAuth><RequireAdmin><AdminUsersPage /></RequireAdmin></RequireAuth>}
      />
    </Routes>
  )
}

export default App
