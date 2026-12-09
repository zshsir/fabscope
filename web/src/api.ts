/** 统一的后端访问层：所有页面共用一套请求与错误处理。 */

const BASE = '/api'

async function get<T>(path: string, params?: Record<string, string | number | undefined>): Promise<T> {
  const qs = new URLSearchParams()
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== '') qs.set(k, String(v))
    }
  }
  const url = `${BASE}${path}${qs.toString() ? `?${qs}` : ''}`
  const res = await fetch(url)
  if (!res.ok) throw new Error(`${res.status} ${res.statusText} · ${url}`)
  return res.json() as Promise<T>
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(`${res.status} ${res.statusText} · ${path}`)
  return res.json() as Promise<T>
}

export interface Kpi {
  wip_pcs: number
  lot_total: number
  avg_yield: number
  yield_delta: number
  utilization: number
  down_tools: number
  hot_lots: number
  hold_lots: number
}

export interface Bottleneck { code: string; name: string; wip: number; cap: number; ratio: number }
export interface Alert { level: 'error' | 'warn' | 'ok'; text: string }

export interface Overview {
  kpi: Kpi
  bottlenecks: Bottleneck[]
  alerts: Alert[]
  equipment_state: Record<string, number>
}

export interface FlowNode {
  id: string; seq: number; name: string; kind: string
  x: number; y: number; w: number; h: number
  wip: number; cap: number; ratio: number
  status: 'normal' | 'busy' | 'blocked' | 'idle'
  cycle_time_h: number
}
export interface FlowEdge { source: string; target: string; kind: 'flow' | 'rework' }
export interface ProcessFlow {
  route: { code: string; name: string; product: string; tech_node: string; step_total: number }
  canvas: { width: number; height: number }
  nodes: FlowNode[]
  edges: FlowEdge[]
}

export interface Lot {
  lot_no: string; route: string; product: string
  step: string; step_name: string; seq: number; seq_total: number; progress: number
  wafers: number; priority: 'hot' | 'normal' | 'low'
  status: 'running' | 'hold' | 'waiting' | 'done'
  hold_reason: string | null; entered_at: string; remain_h: number; overdue: boolean
}
export interface WipList { total: number; items: Lot[] }

export interface WaferItem {
  id: number; wafer_no: number; yield_pct: number
  pattern: string; pattern_label: string
}
export interface LotWafers { lot_no: string; step: string; items: WaferItem[] }

export interface Die { x: number; y: number; ok: number }
export interface WaferDetail {
  id: number; lot_no: string; wafer_no: number
  pattern: string; pattern_label: string
  yield_pct: number; die_total: number; die_good: number; die_fail: number
  dies: Die[]
}

export interface GanttBlock { start: number; end: number; state: string; lot: string }
export interface Tool {
  code: string; name: string; group: string
  utilization: number; current_state: string; blocks: GanttBlock[]
}
export interface EquipmentData {
  window: { start: string; end: string; hours: number }
  tools: Tool[]
  summary: { avg_utilization: number; down: number; total: number }
}

export interface TrendPoint { day: string; yield: number; wafers: number }
export interface YieldTrendData {
  route: string; target: number; points: TrendPoint[]
  spc: { mean: number; ucl: number; lcl: number; sigma: number }
}

export interface Diagnosis {
  pattern: string
  predicted_label: string
  actual: string
  actual_label: string
  correct: boolean
  confidence: number
  reasons: string[]
  features: Record<string, number>
  wafer_no: number
  lot_no: string
}
export interface DefectEval {
  total: number
  accuracy: number
  labels: string[]
  per_pattern: Record<string, { total: number; accuracy: number | null }>
  confusion: Record<string, Record<string, number>>
}


export interface TwinZone {
  kind: string; name: string; group: string; color: string
  active: boolean; step_codes: string[]
}
export interface TwinStep {
  id: number; seq: number; code: string; name: string; kind: string; eq_group: string
  wip: number; wip_cap: number; ratio: number; status: string; cycle_time_h: number
}
export interface TwinTool {
  code: string; name: string; group: string; state: string
  utilization: number; chambers: number; vendor: string
}
export interface TwinLot {
  lot_no: string; step_seq: number; step_code: string; kind: string
  priority: string; status: string; wafer_count: number; progress: number
}
export interface TwinData {
  route: { code: string; name: string; product: string; tech_node: string }
  zones: TwinZone[]
  steps: TwinStep[]
  tools: TwinTool[]
  lots: TwinLot[]
  kpi: Kpi
  alerts: Alert[]
  bottlenecks: Bottleneck[]
  timeline: Record<string, GanttBlock[]>
}

/* ---------- 孪生副驾：ops 是"后端唯一能说的语言"，前端只负责执行 ---------- */

export type OpLevel = 'error' | 'warn' | 'info'

export type CopilotOp =
  | { op: 'camera'; mode: 'overview' | 'top' | 'zone' | 'tool'; target?: string }
  | { op: 'select'; tool: string | null }
  | { op: 'highlight'; tools?: string[]; steps?: string[]; lots?: string[]; level?: OpLevel; label?: string }
  | { op: 'scenario'; id: string; label: string; detail: string; tools?: string[]; steps?: string[]; level?: OpLevel }
  | { op: 'scenario_clear' }
  | { op: 'route'; value: string }

export interface CopilotBar {
  label: string
  value: string
  ratio: number
  color: string
}

/** 后端每类回答给的证据卡形状不同（表格 / 芯片 / 条形），这里不硬统一：
    卡片是"给数字出处"的，形状跟着数字本身的自然形态走。 */
export interface CopilotCard {
  title: string
  rows?: [string, string][]
  chips?: string[]
  bars?: CopilotBar[]
}

export interface CopilotReply {
  question: string
  intent: string
  answer: string
  ops: CopilotOp[]
  cards: CopilotCard[]
  trace: string[]
  followups: string[]
  engine: 'rule' | 'llm'
}

export interface CopilotStatus {
  llm: boolean
  engine: string
  note: string
}

export interface CopilotSuggestion {
  label: string
  hint: string
}

/* ---------- 周报 / 月报 ---------- */

export type Grade = 'good' | 'warn' | 'bad' | 'info'

export interface ReportMetric {
  label: string
  value: string
  unit: string
  grade: Grade
  grade_cn: string
  delta: number | null
  note: string
}
export interface ReportDimension {
  key: string
  name: string
  grade: Grade
  grade_cn: string
  headline: string
  metrics: ReportMetric[]
  findings: string[]
}
export interface ReportData {
  period: 'week' | 'month'
  title: string
  route: string
  window: { start: string; end: string; days: number }
  generated_at: string
  overall: Grade
  overall_cn: string
  summary: string
  thresholds: Record<string, { good: number; warn: number }>
  dimensions: ReportDimension[]
}

export const api = {
  overview: () => get<Overview>('/overview'),
  twin: (route: string) => get<TwinData>('/twin', { route }),
  processFlow: (route: string) => get<ProcessFlow>('/process-flow', { route }),
  wip: (params: { step?: string; status?: string; route?: string; q?: string; limit?: number }) =>
    get<WipList>('/wip', params),
  lotWafers: (lotNo: string) => get<LotWafers>(`/lots/${encodeURIComponent(lotNo)}/wafers`),
  wafer: (id: number) => get<WaferDetail>(`/wafer/${id}`),
  equipment: (hours = 24) => get<EquipmentData>('/equipment', { hours }),
  trend: (route: string, days = 60) => get<YieldTrendData>('/yield/trend', { route, days }),
  diagnose: (id: number) => get<Diagnosis>(`/wafer/${id}/diagnose`),
  defectEval: (limit = 800) => get<DefectEval>('/defect/eval', { limit }),
  // 副驾是 POST（问句可能很长，塞 query 会撞 URL 长度上限）
  ask: (route: string, question: string) =>
    post<CopilotReply>('/copilot/ask', { route, question }),
  suggestions: (route: string) => get<{ items: CopilotSuggestion[] }>('/copilot/suggestions', { route }),
  copilotStatus: () => get<CopilotStatus>('/copilot/status'),
  report: (period: 'week' | 'month', route: string) => get<ReportData>('/report', { period, route }),
  // 导出直接拼 URL 交给 <a download>：浏览器原生下载比 fetch+blob 更省事，
  // 也保留了服务端给的 Content-Disposition 文件名
  reportExportUrl: (period: 'week' | 'month', route: string, fmt: 'md' | 'xlsx') =>
    `/api/report/export?period=${period}&route=${encodeURIComponent(route)}&fmt=${fmt}`,
}
