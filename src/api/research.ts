import { api, getToken, API_BASE_URL } from "@/api/client"

export type Grade = "A" | "B" | "C" | "D"
/** ai = 大模型撰写正文 + 定期报告深读；data = 纯数据版（评分 / 表格 / 规则摘要） */
export type ResearchMode = "ai" | "data"
export const MODE_LABEL: Record<ResearchMode, string> = { ai: "大模型版", data: "纯数据版" }

export const DIM_ORDER = [
  "profitability",
  "growth",
  "health",
  "cashflow",
  "valuation",
  "shareholder",
  "events",
] as const

export type DimSummary = { label: string; score: number | null; max: number }

export type ResearchSummary = {
  id: number
  code: string
  name: string
  industry: string
  mode: ResearchMode
  grade: Grade | null
  total_score: number | null
  coverage: number | null
  dims: Record<string, DimSummary>
  red_flags: number
  data_as_of: string | null
  scoring_version: string
  finished_at: string | null
  updating: boolean
}

export type ScoreItem = {
  key: string
  label: string
  value: number | null
  display: string
  unit?: string | null
  period?: string | null
  source?: string | null
  points: number | null
  max: number | null
  zero: number | null
  full: number | null
  note?: string | null
}

export type SubScore = DimSummary & {
  available: number
  insufficient: boolean
  items: ScoreItem[]
}

export type Fact = {
  value: number
  unit: string
  label: string
  source: string
  period: string | null
  group: string
}

export type RedFlag = { key: string; label: string; detail: string }

export type EventItem = { date: string | null; title: string; url: string | null; tag: string; label: string }
export type NewsItem = { title: string; time: string; source: string; url: string | null }
export type InstReport = { date: string | null; org: string; title: string; rating: string; url: string | null }
/** 定期报告深读条目：quote 为报告原文，page 由程序按原文回查；doc 为出处（如「2026 半年报」，早期报告无此字段 = 年报） */
type PeriodicSource = { quote: string; page: number; doc?: string }
export type AnnualKpi = PeriodicSource & { name: string; value: string; unit: string }
/** list_only：报告只列了风险名称清单、没有逐条展开，多条已合并为一条（title 用顿号连接） */
export type AnnualRisk = PeriodicSource & { title: string; list_only?: boolean }
/** 经营数据「指标 × 报告期」矩阵：金额已换算为亿元，yoy 为原文披露的同比 */
export type KpiCell = { value: string; unit: string; page: number | null; yoy?: string }
export type KpiTable = { docs: string[]; rows: { name: string; cells: Record<string, KpiCell> }[] }
export type AnnualCitation = PeriodicSource & { topic: string; claim: string }

export type PeerRow = {
  code: string
  name: string
  market_cap: number | null
  pe: number | null
  pb: number | null
  roe: number | null
  dividend_yield: number | null
  self: boolean
}
export type PeersBlock = { industry: string; count: number; as_of: string | null; rows: PeerRow[] }

export type TrackingItem = {
  kind: "flag" | "metric" | "event" | "risk" | "next"
  key: string
  label: string
  value: string
  note: string
  url?: string | null
  explain?: { claim: string; doc: string; page: number } | null
}

export type Section = {
  key: string
  title: string
  md: string
  metric_keys: string[]
  ai: boolean
  warning?: string | null
  observations?: string[]
  items?: (EventItem | NewsItem)[]
  reports?: InstReport[]
  profile?: Record<string, string>
  segments?: { name: string; share_fact: string; gm_fact: string }[]
  kpis?: AnnualKpi[]
  kpi_table?: KpiTable
  /** 成长性章：单季序列的报告期（YYYY-MM-DD），对应 facts 里的 q_rev_* / q_np_* / q_gm_* */
  quarters?: string[]
  company_risks?: AnnualRisk[]
  citations?: AnnualCitation[]
  /** 不计分的参考指标 fact id */
  info_facts?: string[]
  peers?: PeersBlock
  tracking?: TrackingItem[]
}

export type SourceInfo = {
  key: string
  label: string
  fetched_at: string | null
  status: "ok" | "cache" | "stale" | "failed"
  error?: string
  url?: string
}

export type ResearchDetail = ResearchSummary & {
  status: string
  sub_scores: Record<string, SubScore>
  red_flags: RedFlag[]
  sections: Section[]
  facts: Record<string, Fact>
  sources: SourceInfo[]
  llm_model: string | null
  created_at: string | null
}

export type HistoryPoint = {
  id: number
  mode: ResearchMode
  total_score: number | null
  grade: Grade | null
  data_as_of: string | null
  scoring_version: string
  finished_at: string | null
}

export type ResearchTask = {
  id: number
  code: string
  name: string
  mode: ResearchMode
  status: "queued" | "running" | "done" | "failed"
  progress: string
  error: string | null
  grade: Grade | null
  total_score: number | null
  created_at: string | null
  finished_at: string | null
}

export type GenerateResult = { code: string; name?: string; ok: boolean; id?: number; reason?: string }

export const fetchResearchList = () => api<ResearchSummary[]>("/research")
export const fetchResearch = (id: number) => api<ResearchDetail>(`/research/${id}`)
export const fetchResearchHistory = (code: string) =>
  api<HistoryPoint[]>(`/research/stock/${code}/history`)

export async function downloadResearchMarkdown(id: number, filename: string) {
  const res = await fetch(`${API_BASE_URL}/research/${id}/markdown`, {
    headers: { Authorization: `Bearer ${getToken() ?? ""}` },
  })
  if (!res.ok) throw new Error(`下载失败 (${res.status})`)
  const url = URL.createObjectURL(new Blob([await res.text()], { type: "text/markdown;charset=utf-8" }))
  const a = document.createElement("a")
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

export type GenerateAllResult = { queued: number; skipped: Record<string, number> }
export type QueueStats = { queued: Record<ResearchMode, number>; running: number }

export const generateResearch = (codes: string[], force: boolean, mode: ResearchMode) =>
  api<GenerateResult[]>("/admin/research", { method: "POST", body: { codes, force, mode } })
/** 全市场纯数据版 */
export const generateAllResearch = (force: boolean) =>
  api<GenerateAllResult>("/admin/research/all", { method: "POST", body: { force } })
export const fetchResearchQueue = () => api<QueueStats>("/admin/research/queue")
export const cancelResearchQueue = (mode: ResearchMode) =>
  api<{ cancelled: number }>(`/admin/research/queue?mode=${mode}`, { method: "DELETE" })
export const fetchResearchTasks = () => api<ResearchTask[]>("/admin/research/tasks")
export const retryResearch = (id: number) =>
  api<ResearchTask>(`/admin/research/${id}/retry`, { method: "POST" })
export const deleteResearch = (id: number) => api(`/admin/research/${id}`, { method: "DELETE" })
