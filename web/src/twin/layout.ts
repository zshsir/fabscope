/**
 * 车间布局：把"工艺数据"翻译成"三维坐标"。
 *
 * 为什么要单独一层：布局是有业务含义的（分区按工艺、机台归组、批次沿产线流动），
 * 它不该散落在 three.js 的建模代码里。抽出来之后布局可以单测，换渲染器也不用重写。
 *
 * 这一版的核心变化——从"七个格子"改成"一条产线"：
 *
 * 1. 工艺区按**首次出现在工艺路线里的顺序**排，而不是按固定清单排。
 *    看板要回答的第一个问题是"这道工序之后去哪"，所以区的摆位必须跟路线一致。
 * 2. 两行蛇形：0 行从左到右，1 行从右到左，行尾用一个 U 型弯接上，
 *    这正是真实 fab 里搬运系统绕 bay 走的样子，也让一条带子能把 16 道工序串成一个闭环。
 * 3. 每一道工序（step）是产线上的**一个工位**，坐标直接落在传送带上，
 *    不是散在区里。批次沿带子前进 = 工艺在推进，这个对应关系必须一一对上。
 * 4. 机台退到工位后方（区内部），产线在区的前沿走——人站在通道里看，
 *    左边是流动的批次，右边是加工它的机台。
 */
import type { TwinData, TwinStep, TwinTool, TwinZone } from '../api'

export const ZONE_W = 22
export const ZONE_D = 15
export const GAP_X = 4
export const GAP_Y = 9
export const COLS = 4

/** 传送带高度与宽度（世界单位）。带子抬到腰高，批次才像"在带上走"而不是"在地上爬" */
export const BELT_Y = 1.15
export const BELT_W = 2.4

export interface P2 {
  x: number
  z: number
}

export interface PlacedTool extends TwinTool {
  pos: P2
}

export interface PlacedStep extends TwinStep {
  pos: P2
  /** 该工位在产线上的切向，批次沿这个方向"排排坐"而不是叠成一堆 */
  dir: P2
  /** 在整条产线上的弧长占比（0..1），跟批回放按它推进 */
  t: number
}

export interface PlacedZone extends TwinZone {
  center: P2
  row: number
  tools: PlacedTool[]
  steps: PlacedStep[]
}

export interface BeltPoint {
  x: number
  z: number
  t: number
}

export interface TwinLayout {
  zones: PlacedZone[]
  /** 产线中心线（含 U 型弯的采样点），一直是"从第 1 道工序走到最后一道" */
  belt: BeltPoint[]
  /** 兼容旧字段：带子相对地面的高度=y 时的水平投影 */
  path: BeltPoint[]
  /** 工步 code -> 坐标 */
  stepPos: Map<string, P2>
  /** 工步 code -> 在带子上的采样点 */
  stations: PlacedStep[]
  /** 每行的产线通道 z（同行的所有 bay 共用一条通道，带子才能连成一条） */
  laneZ: number[]
  bounds: { minX: number; maxX: number; minZ: number; maxZ: number }
  center: P2
}

/** 区在网格里的位置：0 行从左往右，1 行从右往左（蛇形） */
function zoneCell(index: number): { row: number; col: number } {
  const row = Math.floor(index / COLS)
  const inRow = index % COLS
  const col = row % 2 === 0 ? inRow : COLS - 1 - inRow
  return { row, col }
}

function zoneCenter(row: number, col: number, rows: number): P2 {
  return {
    x: (col - (COLS - 1) / 2) * (ZONE_W + GAP_X),
    // 行数不同时以整体为中心，1 行时 row=0 不该被顶到下方
    z: (row - (rows - 1) / 2) * (ZONE_D + GAP_Y),
  }
}

/** 在一条线上均匀撒点：n 个元素居中排列，间距不超过 maxSpan */
function spread(n: number, span: number): number[] {
  if (n <= 0) return []
  if (n === 1) return [0]
  const step = Math.min(span / (n - 1), 7.2)
  const total = step * (n - 1)
  return Array.from({ length: n }, (_, i) => -total / 2 + i * step)
}

export function buildLayout(data: TwinData): TwinLayout {
  /* 区按路线里第一次出现的先后排序：这是"产线顺序"，不是资产清单顺序 */
  const firstSeen = new Map<string, number>()
  for (const s of data.steps) {
    if (!firstSeen.has(s.kind)) firstSeen.set(s.kind, s.seq)
  }
  const zoneSrc = [...data.zones].sort(
    (a, b) => (firstSeen.get(a.kind) ?? 999) - (firstSeen.get(b.kind) ?? 999)
  )
  const rows = Math.max(1, Math.ceil(zoneSrc.length / COLS))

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

  /** 每行的产线通道：贴在该行所有区靠内的一侧，这样两行共用中间那条主通道 */
  const laneZ: number[] = []
  for (let r = 0; r < rows; r++) {
    const c = zoneCenter(r, 0, rows)
    // 0 行在通道上方，用下边缘；末行在下方，用上边缘；中间行取近中线的一侧
    laneZ.push(r === 0 ? c.z + ZONE_D / 2 - 3.2 : c.z - ZONE_D / 2 + 3.2)
  }

  const zones: PlacedZone[] = zoneSrc.map((z, i) => {
    const { row, col } = zoneCell(i)
    const center = zoneCenter(row, col, rows)
    const groupTools = toolsByGroup.get(z.group) ?? []
    const zoneSteps = (stepsByKind.get(z.kind) ?? []).sort((a, b) => a.seq - b.seq)

    const toolXs = spread(groupTools.length, ZONE_W - 9)
    // 工位（缓存）落在通道上，沿通道横向铺开
    const stepXs = spread(zoneSteps.length, ZONE_W - 11)
    // 机台在区内部：离通道更远的那一侧
    const inner = row === 0 ? -1 : 1
    const toolZ = center.z + inner * (ZONE_D / 2 - 3.4)

    return {
      ...z,
      center,
      row,
      tools: groupTools.map((t, k) => ({
        ...t,
        pos: { x: center.x + toolXs[k], z: toolZ },
      })),
      steps: zoneSteps.map((s, k) => ({
        ...s,
        pos: { x: center.x + stepXs[k], z: laneZ[row] },
        dir: { x: row === 0 ? 1 : -1, z: 0 },
        t: 0,
      })),
    }
  })

  /* ---------------- 产线中心线 ----------------
     沿工艺顺序把所有工位串起来；换行时在行尾做一个半圆 U 型弯。
     采样点保持等距感，后续用 CatmullRom 平滑，批次和滚筒都沿它走。 */
  const stepZone = new Map<string, PlacedZone>()
  const stepPos = new Map<string, P2>()
  for (const z of zones) {
    for (const s of z.steps) {
      stepPos.set(s.code, s.pos)
      stepZone.set(s.code, z)
    }
  }

  const ordered = [...data.steps]
    .sort((a, b) => a.seq - b.seq)
    .filter((s) => stepPos.has(s.code))

  const beltRaw: P2[] = []
  const pushPt = (p: P2) => {
    const last = beltRaw[beltRaw.length - 1]
    if (!last || Math.hypot(last.x - p.x, last.z - p.z) > 0.35) beltRaw.push(p)
  }

  /* 换行掉头：用"两段四分之一圆弧 + 一段直行"拼的 C 形，而不是半圆。
     半圆的半径等于两行间距的一半（近 10 米），飞出去就是个大椭圆，
     看起来像赛车场而不是产线；C 形只在行尾伸出去 4 米，贴着区走。 */
  const uTurn = (xEdge: number, fromZ: number, toZ: number, dirSign: number) => {
    const r = 3.6
    const outX = xEdge + r * dirSign
    const zDir = toZ > fromZ ? 1 : -1
    // 出弯的直道起点/终点（避开圆弧半径）
    const zA = fromZ + r * zDir
    const zB = toZ - r * zDir
    // 1/4 弧：沿 +x 出去
    for (let i = 1; i <= 6; i++) {
      const a = (i / 6) * (Math.PI / 2)
      pushPt({
        x: xEdge + Math.sin(a) * r * dirSign,
        z: fromZ + (1 - Math.cos(a)) * r * zDir,
      })
    }
    // 直道
    const straight = Math.abs(zB - zA)
    if (straight > 0.2) {
      const n = Math.max(2, Math.round(straight / 2.4))
      for (let i = 1; i <= n; i++) pushPt({ x: outX, z: zA + ((zB - zA) * i) / n })
    }
    // 1/4 弧：拐回行内的方向
    for (let i = 1; i <= 6; i++) {
      const a = (i / 6) * (Math.PI / 2)
      pushPt({
        x: outX - Math.sin(a) * r * dirSign,
        z: zB + Math.sin(a) * r * zDir,
      })
    }
  }

  let prevRow: number | null = null
  const stationList: PlacedStep[] = []
  for (const s of ordered) {
    const z = stepZone.get(s.code)!
    const p = stepPos.get(s.code)!
    if (prevRow === null) {
      // 起点：从区外侧面把带子引进来，避免"带子凭空起在车间中间"
      pushPt({ x: p.x - (z.row === 0 ? 10 : -10), z: p.z })
    } else if (prevRow !== z.row) {
      // 换行：先走到**上一行**的行尾，再 C 形折到下一行。
      // 0 行是从左往右走的，所以它的行尾在右边界；1 行反过来，行尾在左边界。
      const bb = boundsOf(zones)
      const edgeX = prevRow % 2 === 0 ? bb.maxX + 4 : bb.minX - 4
      pushPt({ x: edgeX, z: laneZ[prevRow] })
      uTurn(edgeX, laneZ[prevRow], laneZ[z.row], prevRow % 2 === 0 ? 1 : -1)
    }
    pushPt(p)
    // 工位本身要占一段带子（不是数学意义上的一个点），前后各补一个点让带子直着穿过工位
    stationList.push({ ...z.steps.find((x) => x.code === s.code)! })
    prevRow = z.row
  }
  // 收尾：从最后一个工位再走一小段，让带子有"继续往后"的样子
  const lastPt = beltRaw[beltRaw.length - 1]
  if (lastPt) pushPt({ x: lastPt.x + (prevRow === 1 ? -12 : 12), z: lastPt.z })

  /* 弧长参数化：批次推进、滚筒间距、跟批回放都按弧长算，按点序号会疏密不均 */
  const lens: number[] = [0]
  for (let i = 1; i < beltRaw.length; i++) {
    lens.push(lens[i - 1] + Math.hypot(beltRaw[i].x - beltRaw[i - 1].x, beltRaw[i].z - beltRaw[i - 1].z))
  }
  const totalLen = Math.max(1e-6, lens[lens.length - 1])
  const belt: BeltPoint[] = beltRaw.map((p, i) => ({ ...p, t: lens[i] / totalLen }))

  const stations: PlacedStep[] = stationList.map((s) => ({
    ...s,
    t: nearestT(belt, s.pos),
  }))

  const zb = boundsOf(zones)
  // 带子的 U 型弯会甩到区外，取景框必须把它一起吃进去，否则全景会切掉半条产线
  const b = {
    minX: Math.min(zb.minX, ...belt.map((p) => p.x)),
    maxX: Math.max(zb.maxX, ...belt.map((p) => p.x)),
    minZ: Math.min(zb.minZ, ...belt.map((p) => p.z)),
    maxZ: Math.max(zb.maxZ, ...belt.map((p) => p.z)),
  }
  return {
    zones,
    belt,
    path: belt,
    stepPos,
    stations,
    laneZ,
    bounds: b,
    center: { x: (b.minX + b.maxX) / 2, z: (b.minZ + b.maxZ) / 2 },
  }
}

/** 给定坐标在带子上的最近点的 t */
function nearestT(belt: BeltPoint[], p: P2): number {
  let best = 0
  let bestD = Infinity
  for (const q of belt) {
    const d = Math.hypot(q.x - p.x, q.z - p.z)
    if (d < bestD) {
      bestD = d
      best = q.t
    }
  }
  return best
}

function boundsOf(zones: PlacedZone[]) {
  const xs = zones.map((z) => z.center.x)
  const zs = zones.map((z) => z.center.z)
  return {
    minX: Math.min(...xs) - ZONE_W / 2,
    maxX: Math.max(...xs) + ZONE_W / 2,
    minZ: Math.min(...zs) - ZONE_D / 2,
    maxZ: Math.max(...zs) + ZONE_D / 2,
  }
}

/**
 * 批次在工位上的排布：沿产线切向排成一列，而不是围成一圈。
 * 围成圈是"仓库"的画法，排成列才对得上"排队过工位"。
 */
export function lotOffset(index: number, total: number): P2 {
  const lane = Math.floor(index / 6)
  const inLane = index % 6
  return { x: -inLane * 0.78 - lane * 0.6, z: (lane % 2 === 0 ? 1 : -1) * 0.62 * (1 + lane * 0.35) }
}
