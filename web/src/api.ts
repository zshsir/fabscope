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
}
