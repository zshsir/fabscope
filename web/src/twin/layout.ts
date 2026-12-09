/**
 * 车间布局计算：把"工艺数据"翻译成"三维坐标"。
 *
 * 为什么单独抽一层：布局是有业务含义的（分区按工艺、机台归组、批次沿路线流动），
 * 它不该散落在 three.js 的建模代码里。抽出来之后，布局可以单测，换渲染器也不用重写。
 *
 * 布局规则（全部由数据推导，不手写坐标）：
 * 1. 七个工艺区按 serpentine（蛇形）排布：单数行从左到右，双数行从右到左，
 *    这样批次沿路线走的时候不会在区之间来回横跳。
 *    用 3 列而不是 4 列，是因为车间是「宽而浅」的：3×3 的占地比例（约 90×66）
 *    更贴近 16:9 屏幕；4 列会横向撑到 122、纵向只剩 41，屏幕上下空一大片。
 * 2. 每个区内，机台靠后墙一字排开，工位（缓存区）靠前墙一字排开，
 *    中间留出「搬运通道」——这正是真实 Fab 的 bay 布局。
 * 3. 路线路径 = 按 seq 依次连接各工位中心点。
 */
import type { TwinData, TwinStep, TwinTool, TwinZone } from '../api'

export const ZONE_W = 26
export const ZONE_D = 16
export const GAP_X = 6
export const GAP_Y = 9
export const COLS = 3

export interface P2 {
  x: number
  z: number
}

export interface PlacedTool extends TwinTool {
  pos: P2
}

export interface PlacedStep extends TwinStep {
  pos: P2
}

export interface PlacedZone extends TwinZone {
  center: P2
  row: number
  tools: PlacedTool[]
  steps: PlacedStep[]
}

export interface TwinLayout {
  zones: PlacedZone[]
  /** 路线路径点，按工步顺序；t ∈ [0,1] 表示在整条路线上的进度，用于着色 */
  path: { x: number; z: number; t: number }[]
  /** 工步 code -> 坐标，批次定位用 */
  stepPos: Map<string, P2>
  bounds: { minX: number; maxX: number; minZ: number; maxZ: number }
  center: P2
}

function zoneCenter(index: number): P2 {
  const row = Math.floor(index / COLS)
  const colInRow = index % COLS
  // 偶数行从左往右，奇数行从右往左，形成蛇形
  const col = row % 2 === 0 ? colInRow : COLS - 1 - colInRow
  return {
    x: (col - (COLS - 1) / 2) * (ZONE_W + GAP_X),
    z: (row - 0.5) * (ZONE_D + GAP_Y),
  }
}

/** 在一条线上均匀撒点：n 个元素居中排列，间距不超过 maxSpan */
function spread(n: number, span: number): number[] {
  if (n <= 0) return []
  if (n === 1) return [0]
  const step = Math.min(span / (n - 1), 6.4)
  const total = step * (n - 1)
  return Array.from({ length: n }, (_, i) => -total / 2 + i * step)
}

export function buildLayout(data: TwinData): TwinLayout {
  const stepsByKind = new Map<string, TwinStep[]>()
  for (const s of data.steps) {
    const arr = stepsByKind.get(s.kind) ?? []
    arr.push(s)
    stepsByKind.set(s.kind, arr)
  }
  const toolsByGroup = new Map<string, TwinTool[]>()
  for (const t of data.tools) {
    const arr = toolsByGroup.get(t.group) ?? []
    arr.push(t)
    toolsByGroup.set(t.group, arr)
  }

  const zones: PlacedZone[] = data.zones.map((z, i) => {
    const center = zoneCenter(i)
    const row = Math.floor(i / COLS)
    const groupTools = toolsByGroup.get(z.group) ?? []
    const zoneSteps = (stepsByKind.get(z.kind) ?? []).sort((a, b) => a.seq - b.seq)

    // 机台靠后墙（z 更小），工位靠前墙（z 更大），中间是搬运通道
    const toolXs = spread(groupTools.length, ZONE_W - 8)
    const stepXs = spread(zoneSteps.length, ZONE_W - 8)

    return {
      ...z,
      center,
      row,
      tools: groupTools.map((t, k) => ({
        ...t,
        pos: { x: center.x + toolXs[k], z: center.z - ZONE_D / 2 + 3.2 },
      })),
      steps: zoneSteps.map((s, k) => ({
        ...s,
        pos: { x: center.x + stepXs[k], z: center.z + ZONE_D / 2 - 4.2 },
      })),
    }
  })

  const stepPos = new Map<string, P2>()
  const stepZone = new Map<string, PlacedZone>()
  for (const z of zones) {
    for (const s of z.steps) {
      stepPos.set(s.code, s.pos)
      stepZone.set(s.code, z)
    }
  }

  /* 路线路径：按工步顺序连接，但跨区时走"搬运通道"而不是直线穿墙。
     真实 Fab 里是天车（AMHS）沿轨道跑，画成直线对角线会显得像随手连线。 */
  const corridorZ = (row: number) => {
    const rowCenter = (row - 0.5) * (ZONE_D + GAP_Y)
    return rowCenter + ZONE_D / 2 + GAP_Y / 2
  }

  const path: { x: number; z: number; t: number }[] = []
  const total = Math.max(1, data.steps.length - 1)
  const push = (p: { x: number; z: number; t: number }) => {
    const last = path[path.length - 1]
    if (!last || Math.abs(last.x - p.x) > 0.01 || Math.abs(last.z - p.z) > 0.01) path.push(p)
  }

  let prevZone: PlacedZone | null = null
  let prevT = 0
  for (const s of data.steps) {
    const p = stepPos.get(s.code)
    const z = stepZone.get(s.code)
    if (!p || !z) continue
    // t 表示"走到整条路线的百分之几"，用来给路径上色（前段冷色、后段暖色），
    // 这样 16 道工序在 7 个区之间来回穿梭时，一眼能看出先后而不是一团乱线。
    const t = (s.seq - 1) / total
    if (prevZone && prevZone !== z) {
      const mid = (prevT + t) / 2
      push({ x: prevZone.center.x, z: corridorZ(prevZone.row), t: mid })
      push({ x: z.center.x, z: corridorZ(prevZone.row), t: mid })
      if (z.row !== prevZone.row) push({ x: z.center.x, z: corridorZ(z.row), t: mid })
    }
    push({ x: p.x, z: p.z, t })
    prevZone = z
    prevT = t
  }

  const xs = zones.map((z) => z.center.x)
  const zs = zones.map((z) => z.center.z)
  const bounds = {
    minX: Math.min(...xs) - ZONE_W / 2,
    maxX: Math.max(...xs) + ZONE_W / 2,
    minZ: Math.min(...zs) - ZONE_D / 2,
    maxZ: Math.max(...zs) + ZONE_D / 2,
  }

  return {
    zones,
    path,
    stepPos,
    bounds,
    center: { x: (bounds.minX + bounds.maxX) / 2, z: (bounds.minZ + bounds.maxZ) / 2 },
  }
}

/** 批次定位：在所属工位上按序号散开，避免几十个批次叠成一个点 */
export function lotOffset(index: number, total: number): P2 {
  if (total <= 1) return { x: 0, z: 0 }
  const ring = Math.floor(index / 8)
  const inRing = index % 8
  const r = 1.6 + ring * 1.5
  const a = (inRing / 8) * Math.PI * 2 + ring * 0.4
  return { x: Math.cos(a) * r, z: Math.sin(a) * r * 0.62 }
}
