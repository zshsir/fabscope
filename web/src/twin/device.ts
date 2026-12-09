/**
 * 半导体设备建模：一台机台不该是"一个方块"。
 *
 * 真实的 Fab 里，刻蚀机、光刻机、CMP 长得完全不一样——形状本身就是信息：
 * 看到一摞圆柱腔体就知道是真空工艺（刻蚀/薄膜），看到大盘子就知道是研磨，
 * 看到长条卧式柜就知道是光刻。如果所有设备都是同一个盒子换颜色，
 * 那用户只能靠标签认设备，三维就退化成了一张带透视的表格。
 *
 * 所以这里按工艺类型分七套形态：
 *   etch / depo  → 平台 + 2~4 个竖直真空腔 + 前面 EFEM 罩
 *   litho        → 卧式长机身 + 顶部光源罩 + 片架
 *   cmp          → 平台 + 大研磨盘 + 偏心抛光头 + 透明护罩
 *   clean        → 台体 + 并排湿法槽 + 顶部排风
 *   metro        → 台体 + 立柱悬臂 + 物镜筒（量测机是"显微镜"不是炉子）
 *   implant      → 长条注入机体 + 前端注入腔 + 顶部线圈
 *
 * 每台设备都带一个真正会动的 EFEM 机械臂（SCARA 两段 + 末端叉子 + 芯片）：
 * 取片 → 转身 → 送入腔口 → 回位，四个动作循环。这是"产线活着"最直接的证据，
 * 比任何闪烁的灯都管用。
 */
import * as THREE from 'three'
import type { TwinTool } from '../api'

export const STATE_COLOR: Record<string, string> = {
  run: '#22c55e',
  idle: '#64748b',
  setup: '#3b82f6',
  pm: '#f59e0b',
  down: '#ef4444',
}

export type Kind = 'litho' | 'etch' | 'depo' | 'implant' | 'cmp' | 'clean' | 'metro'

const HALF_W = 1.7
const HALF_D = 1.5

export interface DeviceAnim {
  group: THREE.Group
  state: string
  kind: Kind
  code: string
  phase: number
  topY: number
  /** SCARA：肩 → 肘 → 腕，三层嵌套，末端是叉子 */
  shoulder?: THREE.Object3D
  elbow?: THREE.Object3D
  wrist?: THREE.Object3D
  /** 叉子上的那片晶圆，送进腔口时隐藏（等于"已放入"） */
  wafer?: THREE.Object3D
  /** 旋转件：光刻卡盘 / CMP 研磨盘 / 量测载物台 */
  chuck?: THREE.Object3D
  /** CMP 抛光头：自转 + 偏心 */
  platen?: THREE.Object3D
  /** 需要按状态脉冲的自发光材质 */
  chamberMats: THREE.MeshStandardMaterial[]
  glowMat: THREE.MeshStandardMaterial
  beaconMat: THREE.MeshStandardMaterial
  portMat: THREE.MeshStandardMaterial
  bodyMats: THREE.MeshStandardMaterial[]
  /** 停机时抖动的主体（整台设备） */
  body: THREE.Object3D
  /** 臂的取放角度，由调用方按周期插值 */
  sweep: { a0: number; a1: number; b0: number; b1: number }
}

export interface BuildCtx {
  track: <T extends THREE.BufferGeometry | THREE.Material>(x: T) => T
}

/** 共享几何与材质：17 台设备如果各建一套，draw call 会翻倍 */
function makePool(track: BuildCtx['track']) {
  const box = (w: number, h: number, d: number) => track(new THREE.BoxGeometry(w, h, d))
  const cyl = (rt: number, rb: number, h: number, seg = 24) =>
    track(new THREE.CylinderGeometry(rt, rb, h, seg))
  return {
    box,
    cyl,
    dark: track(new THREE.MeshStandardMaterial({ color: '#1a2432', roughness: 0.62, metalness: 0.72 })),
    steel: track(new THREE.MeshStandardMaterial({ color: '#8ea6be', roughness: 0.34, metalness: 0.88 })),
    frame: track(new THREE.MeshStandardMaterial({ color: '#93a9c0', roughness: 0.42, metalness: 0.9 })),
    rubber: track(new THREE.MeshStandardMaterial({ color: '#101823', roughness: 0.85, metalness: 0.2 })),
    // 玻璃罩：depthWrite=false 是关键。默认 depthWrite 让半透明面写深度，
    // 会把罩子里面的机械臂按"谁先画"随机遮掉一半——所以臂看着像嵌在塑料里。
    // 关掉深度写入后，臂始终能透出来，只剩一层冷色反光提示"这里有罩子"。
    glass: track(
      new THREE.MeshStandardMaterial({
        color: '#9fd0ec',
        transparent: true,
        opacity: 0.07,
        roughness: 0.06,
        metalness: 0.3,
        side: THREE.DoubleSide,
        depthWrite: false,
      })
    ),
    // 机柜外壳：比纯黑的结构色亮一档，否则整台机器在深色地面上没有体积感
    shell: track(new THREE.MeshStandardMaterial({ color: '#2c3a4a', roughness: 0.46, metalness: 0.78 })),
    chrome: track(
      new THREE.MeshStandardMaterial({
        color: '#dfeaf5',
        emissive: '#5b7fa3',
        emissiveIntensity: 0.25,
        roughness: 0.18,
        metalness: 0.95,
      })
    ),
  }
}

type Pool = ReturnType<typeof makePool>

/** 机身：深钢灰底 + 状态色自发光。状态从缝隙和灯里透出来，不是刷满整台 */
function bodyMat(p: Pool, state: string, track: BuildCtx['track']) {
  const c = new THREE.Color(STATE_COLOR[state] ?? '#64748b')
  return track(
    new THREE.MeshStandardMaterial({
      color: '#2d3a46',
      emissive: c,
      // 0.3 太亮：整台机器会变成一块绿发光体，看不出金属结构。
      // 状态靠信号灯 + 腔口视窗 + 一条 0.14 的自发光底噪来表达就够了
      emissiveIntensity: state === 'run' ? 0.14 : 0.09,
      roughness: 0.44,
      metalness: 0.7,
    })
  )
}

function glowMat(p: Pool, state: string, track: BuildCtx['track']) {
  const c = new THREE.Color(STATE_COLOR[state] ?? '#38bdf8')
  return track(
    new THREE.MeshStandardMaterial({
      color: new THREE.Color('#bae6fd'),
      emissive: c,
      emissiveIntensity: 0.8,
      roughness: 0.2,
      metalness: 0.1,
    })
  )
}

function beaconMat(p: Pool, state: string, track: BuildCtx['track']) {
  const c = new THREE.Color(STATE_COLOR[state] ?? '#64748b')
  return track(
    new THREE.MeshStandardMaterial({
      color: c,
      emissive: c,
      emissiveIntensity: 1.1,
      roughness: 0.28,
      metalness: 0.1,
    })
  )
}

function portMat(p: Pool, state: string, track: BuildCtx['track']) {
  const c = new THREE.Color(STATE_COLOR[state] ?? '#38bdf8')
  return track(
    new THREE.MeshStandardMaterial({
      color: new THREE.Color('#0f2e42'),
      emissive: c,
      emissiveIntensity: 0.5,
      roughness: 0.25,
      metalness: 0.3,
    })
  )
}

/** 一段带关节的 SCARA：肩 → 肘 → 腕，末端叉子托一片晶圆 */
function scara(
  p: Pool,
  track: BuildCtx['track'],
  y: number,
  scale = 1,
  armMat?: THREE.Material
): {
  shoulder: THREE.Group
  elbow: THREE.Group
  wrist: THREE.Group
  wafer: THREE.Mesh
  tip: THREE.Group
} {
  const mat = armMat ?? p.steel
  const shoulder = new THREE.Group()
  shoulder.position.set(0, y, 0)

  const turret = new THREE.Mesh(p.cyl(0.2 * scale, 0.26 * scale, 0.26 * scale), p.dark)
  turret.position.y = 0.05
  shoulder.add(turret)

  const upper = new THREE.Mesh(track(new THREE.BoxGeometry(1.02 * scale, 0.11 * scale, 0.15 * scale)), mat)
  upper.position.set(0.51 * scale, 0.2 * scale, 0)
  shoulder.add(upper)

  const elbow = new THREE.Group()
  elbow.position.set(1.02 * scale, 0.2 * scale, 0)
  shoulder.add(elbow)

  const fore = new THREE.Mesh(track(new THREE.BoxGeometry(0.86 * scale, 0.09 * scale, 0.13 * scale)), mat)
  fore.position.set(0.43 * scale, 0, 0)
  elbow.add(fore)

  const wrist = new THREE.Group()
  wrist.position.set(0.86 * scale, 0, 0)
  elbow.add(wrist)

  const tip = new THREE.Group()
  wrist.add(tip)

  const fork = new THREE.Mesh(track(new THREE.BoxGeometry(0.34 * scale, 0.045 * scale, 0.24 * scale)), p.chrome)
  tip.add(fork)
  // 叉子两只尖端，指向外侧——有开口才像"叉"，不然是块板
  for (const dz of [-0.11, 0.11]) {
    const prong = new THREE.Mesh(track(new THREE.BoxGeometry(0.2 * scale, 0.032 * scale, 0.045 * scale)), p.chrome)
    prong.position.set(0.26 * scale, 0, dz * scale)
    tip.add(prong)
  }

  const wafer = new THREE.Mesh(
    track(new THREE.CylinderGeometry(0.2 * scale, 0.2 * scale, 0.022 * scale, 22)),
    track(
      new THREE.MeshStandardMaterial({
        color: '#1e3a5f',
        emissive: '#67e8f9',
        emissiveIntensity: 0.9,
        roughness: 0.15,
        metalness: 0.5,
      })
    )
  )
  wafer.position.set(0.06 * scale, 0.04 * scale, 0)
  tip.add(wafer)

  return { shoulder, elbow, wrist, wafer, tip }
}

/* ---------------- 各类设备 ---------------- */

function buildVacuum(g: THREE.Group, p: Pool, t: TwinTool, a: DeviceAnim, track: BuildCtx['track']) {
  // 真空腔体设备（Lam Kiyo / AMAT Producer 的共性）：矮平台 + 一摞竖直腔 + 前面 EFEM
  const n = Math.min(4, Math.max(2, t.chambers))
  const platform = new THREE.Mesh(p.box(3.2, 0.5, 2.9), p.shell)
  platform.position.y = 0.25
  g.add(platform)

  // EFEM 罩（前部下层）：玻璃里面能看见机械臂在动。
  // 光有一块玻璃不够——纯玻璃在暗场景里等于没有，所以配一圈细框标出"这是个罩子"。
  const efem = new THREE.Mesh(p.box(2.6, 1.15, 0.92), p.glass)
  efem.position.set(0, 1.08, 0.92)
  g.add(efem)
  const efemFrame = new THREE.Mesh(p.box(2.66, 0.08, 0.96), p.frame)
  efemFrame.position.set(0, 1.66, 0.92)
  g.add(efemFrame)
  const efemBase = new THREE.Mesh(p.box(2.66, 0.1, 0.96), p.shell)
  efemBase.position.set(0, 0.53, 0.92)
  g.add(efemBase)
  for (const sx of [-1, 1]) {
    const post = new THREE.Mesh(p.box(0.07, 1.15, 0.07), p.frame)
    post.position.set(sx * 1.3, 1.08, 1.36)
    g.add(post)
  }

  // 腔体：并排立着，腔高随腔数略降（4 腔的机型本身更矮胖）
  const h = n >= 3 ? 1.55 : 1.8
  const gapX = 1.42 / Math.max(1, n - 1)
  for (let i = 0; i < n; i++) {
    const cx = n === 1 ? 0 : -0.71 + i * gapX
    const cm = glowMat(p, t.state, track)
    const body = new THREE.Mesh(p.cyl(0.62, 0.62, h, 26), p.shell)
    body.position.set(cx, 0.5 + h / 2, -0.55)
    g.add(body)

    // 腔壁腰环 + 顶盖法兰：真实腔体就是这几段拼起来的
    const waist = new THREE.Mesh(p.cyl(0.66, 0.66, 0.1, 26), p.steel)
    waist.position.set(cx, 0.5 + h * 0.62, -0.55)
    g.add(waist)
    const flange = new THREE.Mesh(p.cyl(0.72, 0.72, 0.14, 26), p.frame)
    flange.position.set(cx, 0.5 + h + 0.06, -0.55)
    g.add(flange)

    // 腔顶视窗：运行时有工艺辉光在闪（这就是"正在刻蚀"的那颗像素）
    const lens = new THREE.Mesh(p.cyl(0.26, 0.26, 0.05, 20), cm)
    lens.position.set(cx, 0.5 + h + 0.15, -0.55)
    g.add(lens)
    a.chamberMats.push(cm)

    // 侧向抽气管，接回平台后方
    const pipe = new THREE.Mesh(p.cyl(0.07, 0.07, h * 0.7, 10), p.rubber)
    pipe.position.set(cx + 0.62, 0.5 + h * 0.45, -0.9)
    pipe.rotation.z = 0.06
    g.add(pipe)
  }

  const topY = 0.5 + h + 0.3
  a.topY = topY
  return { armY: 1.32, armScale: 0.72 }
}

function buildLitho(g: THREE.Group, p: Pool, t: TwinTool, a: DeviceAnim, track: BuildCtx['track']) {
  // 光刻机：卧式长机身 + 顶部光源罩，ASML 那种"柜子横躺"的形态
  const body = new THREE.Mesh(p.box(4.4, 1.95, 2.2), p.shell)
  body.position.set(0, 1.1, -0.2)
  g.add(body)

  const hood = new THREE.Mesh(p.box(2.9, 0.62, 1.5), p.frame)
  hood.position.set(-0.4, 2.36, -0.35)
  g.add(hood)
  const hoodTop = new THREE.Mesh(p.box(2.2, 0.12, 1.1), p.dark)
  hoodTop.position.set(-0.4, 2.72, -0.35)
  g.add(hoodTop)

  // 顶部激光器柱
  const laser = new THREE.Mesh(p.cyl(0.17, 0.17, 1.0, 14), p.chrome)
  laser.position.set(1.9, 2.55, -0.8)
  g.add(laser)

  // 侧片架（晶圆库）
  const rack = new THREE.Mesh(p.box(0.85, 1.35, 1.1), p.shell)
  rack.position.set(-2.55, 1.18, -0.1)
  g.add(rack)
  for (let i = 0; i < 3; i++) {
    const slot = new THREE.Mesh(p.box(0.72, 0.05, 0.9), p.steel)
    slot.position.set(-2.55, 0.75 + i * 0.4, -0.1)
    g.add(slot)
  }

  // 前部 EFEM 玻璃罩 + 卡盘（片台在罩子后面转）
  const efem = new THREE.Mesh(p.box(2.2, 1.0, 0.85), p.glass)
  efem.position.set(0.2, 1.0, 1.02)
  g.add(efem)

  const chuck = new THREE.Mesh(p.cyl(0.5, 0.5, 0.1, 24), a.chamberMats[0])
  chuck.position.set(0.9, 1.52, -0.4)
  g.add(chuck)

  a.chuck = chuck
  a.topY = 2.95
  return { armY: 1.3, armScale: 0.78 }
}

function buildCmp(g: THREE.Group, p: Pool, t: TwinTool, a: DeviceAnim, track: BuildCtx['track']) {
  // CMP：一个大研磨盘 + 偏心抛光头，一眼该认出是"研磨"
  const base = new THREE.Mesh(p.box(3.3, 0.62, 2.9), p.shell)
  base.position.y = 0.31
  g.add(base)
  const deck = new THREE.Mesh(p.box(3.0, 0.16, 2.6), p.frame)
  deck.position.y = 0.7
  g.add(deck)

  const platen = new THREE.Mesh(p.cyl(1.12, 1.12, 0.16, 36), p.rubber)
  platen.position.y = 0.86
  g.add(platen)
  // 抛光垫的纹路：几圈亮环，转起来才看得出在转
  for (const r of [0.35, 0.68, 0.95]) {
    const ring = new THREE.Mesh(track(new THREE.TorusGeometry(r, 0.02, 6, 40)), p.steel)
    ring.rotation.x = Math.PI / 2
    ring.position.y = 0.95
    platen.add(ring)
  }
  a.chuck = platen

  // 抛光头：偏心 + 自转
  const head = new THREE.Group()
  head.position.set(0.42, 1.02, 0.3)
  g.add(head)
  const pad = new THREE.Mesh(p.cyl(0.42, 0.42, 0.1, 26), a.chamberMats[0])
  head.add(pad)
  const shaft = new THREE.Mesh(p.cyl(0.1, 0.1, 0.9, 14), p.steel)
  shaft.position.y = 0.5
  head.add(shaft)
  a.platen = head

  // 透明护罩：研磨会甩浆料，真实机台是罩起来的
  const guard = new THREE.Mesh(
    track(new THREE.CylinderGeometry(1.3, 1.3, 0.75, 30, 1, true)),
    p.glass
  )
  guard.position.y = 1.15
  g.add(guard)

  a.topY = 1.9
  return { armY: 1.55, armScale: 0.62 }
}

function buildClean(g: THREE.Group, p: Pool, t: TwinTool, a: DeviceAnim, track: BuildCtx['track']) {
  // 湿法清洗：并排的槽体 + 顶部排风，SCREEN SU-3100 就是一台大槽子
  const base = new THREE.Mesh(p.box(3.4, 1.0, 2.5), p.shell)
  base.position.y = 0.5
  g.add(base)

  const n = Math.min(4, Math.max(2, t.chambers))
  const gap = 0.9
  for (let i = 0; i < n; i++) {
    const cx = (i - (n - 1) / 2) * gap
    const well = new THREE.Mesh(p.box(0.7, 0.42, 1.9), p.rubber)
    well.position.set(cx, 1.14, 0)
    g.add(well)
    // 槽内液面：工艺色，运行时轻微起伏
    const liquid = new THREE.Mesh(p.box(0.6, 0.04, 1.78), a.chamberMats[0] ?? glowMat(p, t.state, track))
    liquid.position.set(cx, 1.3, 0)
    g.add(liquid)
    a.chamberMats.push(liquid.material as THREE.MeshStandardMaterial)
  }

  const hood = new THREE.Mesh(p.box(3.3, 0.2, 2.3), p.frame)
  hood.position.y = 1.95
  g.add(hood)
  const duct = new THREE.Mesh(p.cyl(0.24, 0.24, 1.0, 14), p.steel)
  duct.position.set(1.1, 2.5, -0.6)
  g.add(duct)

  a.topY = 2.1
  return { armY: 1.5, armScale: 0.6 }
}

function buildMetro(g: THREE.Group, p: Pool, t: TwinTool, a: DeviceAnim, track: BuildCtx['track']) {
  // 量测：不是炉子，是台"显微镜"——载物台 + 立柱 + 悬臂 + 物镜筒
  const base = new THREE.Mesh(p.box(3.0, 0.6, 2.6), p.shell)
  base.position.y = 0.3
  g.add(base)
  const stone = new THREE.Mesh(p.box(1.7, 0.26, 1.5), p.frame)
  stone.position.y = 0.73
  g.add(stone)

  const stage = new THREE.Mesh(p.cyl(0.56, 0.56, 0.09, 26), a.chamberMats[0])
  stage.position.set(-0.1, 0.9, 0.1)
  g.add(stage)
  a.chuck = stage

  const column = new THREE.Mesh(p.box(0.4, 1.9, 0.4), p.shell)
  column.position.set(1.05, 1.75, -0.6)
  g.add(column)

  const arm = new THREE.Mesh(p.box(1.5, 0.26, 0.4), p.steel)
  arm.position.set(0.35, 2.6, -0.6)
  g.add(arm)

  const lens = new THREE.Mesh(p.cyl(0.15, 0.2, 0.62, 16), p.chrome)
  lens.position.set(-0.22, 2.2, -0.1)
  g.add(lens)
  const lensGlow = new THREE.Mesh(p.cyl(0.09, 0.09, 0.06, 14), a.chamberMats[0])
  lensGlow.position.set(-0.22, 1.86, -0.1)
  g.add(lensGlow)

  a.topY = 2.75
  return { armY: 1.45, armScale: 0.6 }
}

function buildImplant(g: THREE.Group, p: Pool, t: TwinTool, a: DeviceAnim, track: BuildCtx['track']) {
  // 离子注入：长条机体 + 前端注入腔 + 顶部线圈（VIISta 那种"长条形炮"）
  const body = new THREE.Mesh(p.box(4.3, 1.7, 1.85), p.shell)
  body.position.set(0, 1.05, -0.1)
  g.add(body)

  const terminal = new THREE.Mesh(p.box(1.25, 1.25, 1.5), p.dark)
  terminal.position.set(-2.35, 1.15, -0.1)
  g.add(terminal)
  const termCap = new THREE.Mesh(p.cyl(0.62, 0.62, 0.2, 22), p.frame)
  termCap.position.set(-2.35, 1.86, -0.1)
  g.add(termCap)

  // 顶部三只线圈
  for (let i = 0; i < 3; i++) {
    const coil = new THREE.Mesh(track(new THREE.TorusGeometry(0.34, 0.07, 8, 24)), p.chrome)
    coil.rotation.x = Math.PI / 2
    coil.position.set(-0.9 + i * 0.85, 2.0, -0.1)
    g.add(coil)
  }

  const endstation = new THREE.Mesh(p.cyl(0.72, 0.72, 1.15, 26), p.shell)
  endstation.position.set(2.05, 1.32, -0.1)
  g.add(endstation)
  const esLens = new THREE.Mesh(p.cyl(0.3, 0.3, 0.05, 20), a.chamberMats[0])
  esLens.position.set(2.05, 1.92, -0.1)
  g.add(esLens)
  a.chamberMats.push(esLens.material as THREE.MeshStandardMaterial)

  a.topY = 2.15
  return { armY: 1.25, armScale: 0.66 }
}

const BUILDERS: Record<Kind, typeof buildVacuum> = {
  etch: buildVacuum,
  depo: buildVacuum,
  litho: buildLitho,
  cmp: buildCmp,
  clean: buildClean,
  metro: buildMetro,
  implant: buildImplant,
}

export function kindOf(group: string): Kind {
  const g = (group || '').toUpperCase()
  if (g.startsWith('LITHO')) return 'litho'
  if (g.startsWith('ETCH')) return 'etch'
  if (g.startsWith('DEPO')) return 'depo'
  if (g.startsWith('IMPL')) return 'implant'
  if (g.startsWith('CMP')) return 'cmp'
  if (g.startsWith('CLEAN')) return 'clean'
  return 'metro'
}

/**
 * 造一台设备。返回的对象带着所有需要每帧驱动的部件，
 * 调用方只管按 state 改角度和自发光强度。
 */
export function buildDevice(
  t: TwinTool,
  x: number,
  z: number,
  ctx: BuildCtx,
  phase: number
): DeviceAnim {
  const track = ctx.track
  const p = makePool(track)
  const kind = kindOf(t.group)

  const group = new THREE.Group()
  group.position.set(x, 0, z)
  group.userData = { kind: 'tool', code: t.code }

  const a: DeviceAnim = {
    group,
    state: t.state,
    kind,
    code: t.code,
    phase,
    topY: 2.6,
    chamberMats: [],
    glowMat: glowMat(p, t.state, track),
    beaconMat: beaconMat(p, t.state, track),
    portMat: portMat(p, t.state, track),
    bodyMats: [bodyMat(p, t.state, track)],
    body: group,
    sweep: { a0: -0.9, a1: 0.55, b0: 1.25, b1: -0.35 },
  }

  // 统一底座：所有设备都坐在地脚上，不是直接戳进地板
  const plinth = new THREE.Mesh(p.box(3.5, 0.16, 3.1), p.rubber)
  plinth.position.y = 0.08
  group.add(plinth)

  const cfg = BUILDERS[kind](group, p, t, a, track)

  // EFEM 机械臂：放在罩子里的前部，所有类型都有（CMP 也有上游供片臂）
  const arm = scara(p, track, cfg.armY, cfg.armScale)
  arm.shoulder.position.x = kind === 'litho' ? 0.2 : 0
  arm.shoulder.position.z = kind === 'cmp' ? 1.05 : 0.95
  arm.shoulder.rotation.y = a.sweep.a0
  arm.elbow.rotation.y = a.sweep.b0
  group.add(arm.shoulder)
  a.shoulder = arm.shoulder
  a.elbow = arm.elbow
  a.wrist = arm.wrist
  a.wafer = arm.wafer

  // FOUP 进料口：正面三只（真实 EFEM 的 load port）
  for (let i = 0; i < 3; i++) {
    const housing = new THREE.Mesh(p.box(0.6, 0.46, 0.18), p.shell)
    housing.position.set(-0.85 + i * 0.85, 0.44, HALF_D - 0.07)
    group.add(housing)
    // 只有一条缝在发光：FOUP 在位是"有个小灯亮着"，不是整块门发光
    const seam = new THREE.Mesh(p.box(0.48, 0.05, 0.04), a.portMat)
    seam.position.set(-0.85 + i * 0.85, 0.56, HALF_D - 0.16)
    group.add(seam)
    const lip = new THREE.Mesh(p.box(0.68, 0.05, 0.24), p.frame)
    lip.position.set(-0.85 + i * 0.85, 0.7, HALF_D - 0.07)
    group.add(lip)
  }

  // 机台状态条：面板前沿一条 6cm 的光带。
  // 真实设备就是这么标状态的——一条 LED strip，不是把整个机柜刷成绿色。
  const stripe = new THREE.Mesh(p.box(2.9, 0.07, 0.05), a.bodyMats[0])
  stripe.position.set(0, 0.2, HALF_D - 0.02)
  group.add(stripe)
  const stripeSide = [1, -1].map((sx) => {
    const m = new THREE.Mesh(p.box(0.05, 0.07, 2.4), a.bodyMats[0])
    m.position.set(sx * (HALF_W - 0.02), 0.2, 0)
    group.add(m)
    return m
  })

  // 信号灯：立在右后角。全景下最先要读到的那颗像素
  const beacon = new THREE.Mesh(p.cyl(0.13, 0.16, 0.72, 14), a.beaconMat)
  beacon.position.set(HALF_W - 0.12, a.topY + 0.28, -HALF_D + 0.3)
  group.add(beacon)
  const beaconCap = new THREE.Mesh(p.cyl(0.17, 0.17, 0.06, 14), p.dark)
  beaconCap.position.set(HALF_W - 0.12, a.topY + 0.66, -HALF_D + 0.3)
  group.add(beaconCap)

  return a
}
