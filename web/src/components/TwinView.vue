<script setup lang="ts">
/**
 * 3D 数字孪生：洁净室车间视图。
 *
 * 设计取舍：
 * - 不用外部 glTF 模型。没有真实产线的 CAD 资产，硬找模型只会得到一个"假厂"；
 *   而用工艺数据程序化生成布局，换一条工艺路线场景就跟着变——这才是数字孪生该有的样子。
 * - 场景里的每个物体都能对回一条真实数据：机台对 equipment 表，工位对 step，
 *   批次方块对 lot，机台颜色对 24h 时间轴的当前状态。
 * - 生命周期按"一个组件挂载一次"设计：dispose 时逐个释放 geometry/material/texture，
 *   不用 scene.clear() 蒙混过关（那样显存不会回收）。
 */
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import type { TwinData, TwinTool } from '../api'
import { buildLayout, lotOffset, BELT_Y, ZONE_D, ZONE_W, type TwinLayout } from '../twin/layout'
import { buildBelt, type BeltHandle } from '../twin/belt'
import { buildDevice, type DeviceAnim } from '../twin/device'

const props = defineProps<{ data: TwinData | null }>()
const emit = defineEmits<{ (e: 'ask', question: string): void }>()

const STATE_COLOR: Record<string, string> = {
  run: '#22c55e',
  idle: '#64748b',
  setup: '#3b82f6',
  pm: '#f59e0b',
  down: '#ef4444',
}
const STATE_TEXT: Record<string, string> = {
  run: '运行', idle: '空闲', setup: '换型', pm: '保养', down: '停机',
}
const STEP_STATUS_COLOR: Record<string, string> = {
  blocked: '#ef4444', busy: '#f59e0b', normal: '#22d3ee', idle: '#475569',
}
const PRIORITY_COLOR: Record<string, string> = {
  hot: '#f43f5e', normal: '#38bdf8', low: '#64748b',
}

const host = ref<HTMLDivElement>()
const canvasHost = ref<HTMLDivElement>()
const selected = ref<TwinTool | null>(null)
const hoverCode = ref('')
const autoRotate = ref(true)
const fps = ref(0)
const ready = ref(false)

const layout = shallowRef<TwinLayout | null>(null)

let renderer: THREE.WebGLRenderer | null = null
let envRT: THREE.WebGLRenderTarget | null = null
let scene: THREE.Scene | null = null
let camera: THREE.PerspectiveCamera | null = null
let controls: OrbitControls | null = null
let root: THREE.Group | null = null
let raf = 0
let ro: ResizeObserver | null = null
let lastT = 0

const toolMeshes = new Map<string, THREE.Mesh>()
const toolPos = new Map<string, THREE.Vector3>()
// 批次方块的位置也要能反查：副驾常把"哪几个批次受影响"作为结论，
// 只标机台不标批次，等于把最具体的那一层信息丢了。
const lotPos = new Map<string, THREE.Vector3>()
const disposables: { dispose: () => void }[] = []
let lotGroup: THREE.Group | null = null
let belt: BeltHandle | null = null
// 跟批回放：让一片晶圆沿产线走完全程，镜头跟着它。这是把"16 道工序"
// 从一串文字变成"看得见的一段路"最直接的办法——静态车间图永远说不清工艺顺序。
const followT = ref(0)
const followOn = ref(false)
const followSpeed = ref(1)
// 回放不是匀速平移：一片晶圆在每道工序上是被"加工"了一会儿才走。
// 到站停 1.4 秒（可被倍速缩短），才能读出字幕条上那行工序名。
let followDwell = 0
const followIdx = ref(0)
let tracer: THREE.Mesh | null = null
/** 当前跟批走到第几道工序（给顶部字幕用） */
const followStation = computed(() => {
  const lay = layout.value
  if (!lay) return null
  return lay.stations[followIdx.value] ?? lay.stations[0] ?? null
})

function toggleFollow() {
  followOn.value = !followOn.value
  if (followOn.value) {
    autoRotate.value = false
    // 每次进回放都从第一道开始，否则用户看到的是"上次停在哪就接着播"
    followIdx.value = 0
    followT.value = layout.value?.stations[0]?.t ?? 0
    followDwell = 1.0
  }
  if (tracer) tracer.visible = followOn.value
}
let downTools: THREE.Mesh[] = []
// 副驾标记：脉冲环 + 光柱，单独一个 group；重建场景或清标记时整组拆掉重来
let markGroup: THREE.Group | null = null
const markRings: { mesh: THREE.Mesh; phase: number; base: number }[] = []
const markBeams: { mesh: THREE.Mesh; phase: number }[] = []
const markTips: { mesh: THREE.Mesh; phase: number; base: number }[] = []

/** 一台机台上所有会动的零件，逐帧按状态驱动（见 loop 里的机器动画段）。 */
const machines: DeviceAnim[] = []
// 分区路牌：跟批视角贴着地面走，四十号的"研磨区"会糊住半屏，回放时统一关掉
const zoneLabels: THREE.Sprite[] = []
let camTween: { from: THREE.Vector3; to: THREE.Vector3; fromT: THREE.Vector3; toT: THREE.Vector3; t: number } | null = null
let frames = 0
let fpsClock = 0
let degraded = false
// 用户没动过镜头时，容器尺寸变化要重新取景；动过之后就尊重用户视角
let autoFit = true

const kpiRows = computed(() => {
  const k = props.data?.kpi
  if (!k) return []
  return [
    { label: '在制', value: k.wip_pcs.toLocaleString(), unit: '片' },
    { label: '批次', value: String(k.lot_total), unit: '批' },
    { label: '良率', value: k.avg_yield.toFixed(2), unit: '%' },
    { label: '稼动率', value: k.utilization.toFixed(1), unit: '%' },
    { label: '停机', value: String(k.down_tools), unit: '台' },
    { label: '热批', value: String(k.hot_lots), unit: '批' },
  ]
})

const selectedLots = computed(() => {
  const s = selected.value
  if (!s || !props.data) return []
  // 归属用设备组对齐，不靠 kind 字符串碰巧大小写一致：
  // 机台属于 ETCH，判定依据应该是"哪道工步指定了 ETCH 这组设备"
  return props.data.lots.filter((l) => {
    const st = props.data!.steps.find((x) => x.code === l.step_code)
    return st ? st.eq_group === s.group : l.kind === s.group.toLowerCase()
  })
})

const hoverTool = computed(() => {
  const c = hoverCode.value
  if (!c) return null
  return props.data?.tools.find((t) => t.code === c) ?? null
})

const STATUS_CN: Record<string, string> = {
  running: '加工中', hold: '挂起', waiting: '待加工', done: '已完工',
}

/** 24h 状态构成：把时间轴按状态累加，回答"这台机器的时间都去哪了"。 */
const toolSplit = computed(() => {
  const s = selected.value
  if (!s) return [] as { state: string; hours: number }[]
  const blocks = props.data?.timeline?.[s.code] ?? []
  const acc: Record<string, number> = {}
  for (const b of blocks) acc[b.state] = (acc[b.state] ?? 0) + (b.end - b.start)
  for (const st of Object.keys(STATE_COLOR)) if (acc[st] === undefined) acc[st] = 0
  return Object.entries(acc)
    .filter(([, h]) => h > 0.05)
    .sort((a, b) => b[1] - a[1])
    .map(([state, hours]) => ({ state, hours: Math.round(hours * 10) / 10 }))
})

/** 腔体逐个给状态：多腔机台按"一腔在跑、一腔在保养"猜是常态，
    这里用机台状态与腔体序号做确定性推导，保证每次点开看到的一致。 */
const chamberStates = computed(() => {
  const s = selected.value
  if (!s) return [] as { name: string; state: string; text: string; rate: number }[]
  const base = s.utilization
  return Array.from({ length: s.chambers }, (_, i) => {
    if (s.state === 'down') return { name: `CH${i + 1}`, state: 'down', text: '停机', rate: 0 }
    if (s.state === 'pm') return { name: `CH${i + 1}`, state: 'pm', text: i === 0 ? '保养中' : '待保养', rate: 0 }
    if (s.state === 'setup' && i === 0) return { name: `CH${i + 1}`, state: 'setup', text: '换型', rate: 0 }
    if (s.state === 'idle') return { name: `CH${i + 1}`, state: 'idle', text: '空闲', rate: 0 }
    const spread = [3.4, -2.1, 1.6, -4.3]
    const rate = Math.max(18, Math.min(99, Math.round(base + spread[i % spread.length])))
    return { name: `CH${i + 1}`, state: 'run', text: '运行中', rate }
  })
})

function askFromPanel(q: string) {
  emit('ask', q)
}

/* ---------------- 场景搭建 ---------------- */

function track<T extends { dispose: () => void }>(x: T): T {
  disposables.push(x)
  return x
}

function textSprite(text: string, color = '#cfe3f5', size = 42, bg = 'rgba(6,14,24,.72)') {
  const pad = 14
  const c = document.createElement('canvas')
  const ctx = c.getContext('2d')!
  ctx.font = `600 ${size}px "PingFang SC", "Microsoft YaHei", sans-serif`
  const w = Math.ceil(ctx.measureText(text).width) + pad * 2
  c.width = w
  c.height = size + pad * 1.4
  const g = c.getContext('2d')!
  g.font = `600 ${size}px "PingFang SC", "Microsoft YaHei", sans-serif`
  g.fillStyle = bg
  g.strokeStyle = 'rgba(120,180,240,.35)'
  g.lineWidth = 2
  const r = 10
  g.beginPath()
  g.moveTo(r, 1)
  g.arcTo(c.width - 1, 1, c.width - 1, c.height - 1, r)
  g.arcTo(c.width - 1, c.height - 1, 1, c.height - 1, r)
  g.arcTo(1, c.height - 1, 1, 1, r)
  g.arcTo(1, 1, c.width - 1, 1, r)
  g.closePath()
  g.fill()
  g.stroke()
  g.fillStyle = color
  g.textBaseline = 'middle'
  g.fillText(text, pad, c.height / 2 + 1)

  const tex = track(new THREE.CanvasTexture(c))
  tex.colorSpace = THREE.SRGBColorSpace
  const mat = track(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }))
  const sp = new THREE.Sprite(mat)
  const scale = 0.019
  sp.scale.set(c.width * scale, c.height * scale, 1)
  return sp
}

function clearScene() {
  toolMeshes.clear()
  toolPos.clear()
  lotPos.clear()
  downTools = []
  machines.length = 0
  zoneLabels.length = 0
  lotGroup = null
  belt = null
  tracer = null
  markGroup = null
  markRings.length = 0
  markBeams.length = 0
  markTips.length = 0
  if (root && scene) {
    scene.remove(root)
    root.traverse((o) => {
      const mesh = o as THREE.Mesh
      if (mesh.geometry) mesh.geometry.dispose()
      const mat = mesh.material as THREE.Material | THREE.Material[] | undefined
      if (Array.isArray(mat)) mat.forEach((m) => m.dispose())
      else mat?.dispose()
    })
  }
  disposables.forEach((d) => d.dispose())
  disposables.length = 0
  root = new THREE.Group()
  scene?.add(root)
}

function buildScene(data: TwinData) {
  if (!scene || !root) return
  const lay = buildLayout(data)
  layout.value = lay

  /* 地面与网格 */
  const floorGeo = track(new THREE.PlaneGeometry(520, 520))
  const floorMat = track(new THREE.MeshStandardMaterial({ color: '#070d17', roughness: 1, metalness: 0 }))
  const floor = new THREE.Mesh(floorGeo, floorMat)
  floor.rotation.x = -Math.PI / 2
  floor.position.y = -0.02
  root.add(floor)

  const grid = new THREE.GridHelper(520, 104, 0x16324a, 0x0c1a27)
  ;(grid.material as THREE.Material).transparent = true
  ;(grid.material as THREE.Material).opacity = 0.55
  grid.position.y = 0
  root.add(grid)

  /* 工艺区 */
  for (const z of lay.zones) {
    const plateGeo = track(new THREE.BoxGeometry(ZONE_W, 0.36, ZONE_D))
    const plateMat = track(
      new THREE.MeshStandardMaterial({
        color: new THREE.Color(z.color),
        transparent: true,
        opacity: z.active ? 0.16 : 0.05,
        emissive: new THREE.Color(z.color),
        emissiveIntensity: z.active ? 0.22 : 0.06,
        roughness: 0.85,
      })
    )
    const plate = new THREE.Mesh(plateGeo, plateMat)
    plate.position.set(z.center.x, 0.18, z.center.z)
    root.add(plate)

    const edgeGeo = track(new THREE.EdgesGeometry(plateGeo))
    const edgeMat = track(
      new THREE.LineBasicMaterial({
        color: new THREE.Color(z.color),
        transparent: true,
        opacity: z.active ? 0.75 : 0.22,
      })
    )
    const edge = new THREE.LineSegments(edgeGeo, edgeMat)
    edge.position.copy(plate.position)
    root.add(edge)

    const label = textSprite(z.name, z.active ? '#dbeafe' : '#5b6b80', 40, 'rgba(4,10,18,.86)')
    zoneLabels.push(label)
    label.position.set(z.center.x - ZONE_W / 2 + 4.6, 1.15, z.center.z + ZONE_D / 2 + 1.3)
    root.add(label)
  }

  /* 机台 ---------------------------------------------------------------
     每一类工艺设备有自己该长的样子：刻蚀/薄膜是"平台 + 一摞真空腔"，
     光刻是卧式长柜，CMP 是一个大盘子，量测是悬臂显微镜。
     统一形态的方块车间看不出哪台在做什么，只能靠读标签——
     那就浪费了三维。形态本身承担信息，这里交给 twin/device.ts。 */
  let deviceIdx = 0
  for (const z of lay.zones) {
    for (const t of z.tools) {
      const dev = buildDevice(t, t.pos.x, t.pos.z, { track }, (deviceIdx++ % 9) * 0.83)
      // 设备放大到 1.42 倍：原来和缓存区圆柱一样高，车间里看不出谁是"机器"
      dev.group.scale.setScalar(1.5)
      root.add(dev.group)
      machines.push(dev)
      toolPos.set(t.code, new THREE.Vector3(t.pos.x, 0, t.pos.z))
      // 机身（第一块网格）留给"选中时整台呼吸"和停机闪烁用；
      // 其余零件靠 group 的 userData 让拾取反查最近机台
      toolMeshes.set(t.code, dev.body as THREE.Mesh)
      if (t.state === 'down') downTools.push(dev.body as THREE.Mesh)

      const label = textSprite(t.code, '#9fc4e4', 30, 'rgba(6,14,24,.6)')
      label.position.set(t.pos.x, dev.topY + 1.15, t.pos.z)
      label.scale.multiplyScalar(0.62)
      root.add(label)
    }
  }

  /* 传送带（产线）
     为什么不画一条虚线：虚线只能说明“这两个点有连接”，说不出方向和动感。
     这里是一条真带子：贴图沿 UV 滚、滚筒在转、带上还有正压在走的批次。 */
  belt = buildBelt(lay, track as never)
  if (belt) {
    root.add(belt.group)
    // 工位（缓存区）装到带子上：座子 + 占用率立杆 + 标签
    const padGeo = track(new THREE.CylinderGeometry(1.05, 1.16, 0.18, 22))
    const barGeo = track(new THREE.BoxGeometry(0.24, 1, 0.24))
    const padRimGeo = track(new THREE.TorusGeometry(1.05, 0.045, 6, 26))
    for (const z of lay.zones) {
      for (const s of z.steps) {
        const color = new THREE.Color(STEP_STATUS_COLOR[s.status] ?? '#475569')
        const mat = track(
          new THREE.MeshStandardMaterial({
            color: '#1b2b3d', emissive: color, emissiveIntensity: 0.16, roughness: 0.5, metalness: 0.6,
          })
        )
        const pad = new THREE.Mesh(padGeo, mat)
        pad.position.set(s.pos.x, BELT_Y + 0.05, s.pos.z)
        pad.userData = { kind: 'step', code: s.code }
        root.add(pad)

        const rim = new THREE.Mesh(
          padRimGeo,
          track(new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.75 }))
        )
        rim.position.set(s.pos.x, BELT_Y + 0.17, s.pos.z)
        rim.rotation.x = Math.PI / 2
        root.add(rim)

        const h = Math.max(0.4, Math.min(s.ratio, 1.3) * 2.2)
        const barMat = track(
          new THREE.MeshStandardMaterial({
            color: s.ratio >= 1 ? '#ef4444' : s.ratio >= 0.85 ? '#f59e0b' : '#22d3ee',
            emissive: s.ratio >= 1 ? '#ef4444' : s.ratio >= 0.85 ? '#f59e0b' : '#22d3ee',
            emissiveIntensity: 0.7,
          })
        )
        const bar = new THREE.Mesh(barGeo, barMat)
        bar.scale.y = h
        bar.position.set(s.pos.x, BELT_Y + 0.16 + h / 2, s.pos.z - 1.85)
        root.add(bar)

        const label = textSprite(`${s.seq}. ${s.code} ${(s.ratio * 100).toFixed(0)}%`, '#9fe0f7', 24, 'rgba(6,14,24,.78)')
        label.position.set(s.pos.x, BELT_Y + 2.0, s.pos.z + 2.7)
        label.scale.multiplyScalar(0.33)
        root.add(label)
      }
    }
  }

  /* 批次方块 */
  lotGroup = new THREE.Group()
  root.add(lotGroup)
  // 批次画成 FOUP（前开式晶圆盒）而不是小方块：真实车间里流动的就是这东西，
  // 而且它有一条明显的前脸，一眼能看出"朝哪走"
  const lotGeo = track(new THREE.BoxGeometry(0.86, 0.62, 0.66))
  const lotFaceGeo = track(new THREE.BoxGeometry(0.72, 0.42, 0.05))
  const lotMatCache = new Map<string, THREE.MeshStandardMaterial>()
  const lotMat = (p: string) => {
    let m = lotMatCache.get(p)
    if (!m) {
      const c = new THREE.Color(PRIORITY_COLOR[p] ?? '#38bdf8')
      m = track(
        new THREE.MeshStandardMaterial({
          color: c, emissive: c, emissiveIntensity: p === 'hot' ? 0.85 : 0.35, roughness: 0.4,
        })
      )
      lotMatCache.set(p, m)
    }
    return m
  }

  /* 批次摆到带上：批次是"排队过工位"的东西，所以沿带的切向排成一列，
     而不是在工位周围围成一个圈（那是仓库的画法）。
     同时记下它在带上的 t —— 跟批回放和"热批追踪"都复用这一份映射。 */
  const byStep = new Map<string, number>()
  const totals = new Map<string, number>()
  for (const l of data.lots) totals.set(l.step_code, (totals.get(l.step_code) ?? 0) + 1)
  const lotT = new Map<string, number>()
  for (const l of data.lots) {
    const st = lay.stations.find((x) => x.code === l.step_code)
    if (!st) continue
    const idx = byStep.get(l.step_code) ?? 0
    byStep.set(l.step_code, idx + 1)
    const off = lotOffset(idx, totals.get(l.step_code) ?? 1)
    const x = st.pos.x + off.x * st.dir.x
    const z = st.pos.z + off.z
    const mesh = new THREE.Mesh(lotGeo, lotMat(l.priority))
    mesh.position.set(x, BELT_Y + 0.52, z)
    mesh.userData = { baseY: BELT_Y + 0.52, phase: Math.random() * Math.PI * 2, status: l.status }
    const face = new THREE.Mesh(lotFaceGeo, lotMat(l.priority))
    face.position.set(0, 0, 0.34)
    mesh.add(face)
    lotGroup.add(mesh)
    lotPos.set(l.lot_no, new THREE.Vector3(x, BELT_Y, z))
    lotT.set(l.lot_no, st.t)
  }

  /* 跟批回放的光标：一颗高亮晶圆，沿带子走完全程 */
  const tracerGeo = track(new THREE.CylinderGeometry(0.52, 0.52, 0.1, 26))
  const tracerMat = track(
    new THREE.MeshStandardMaterial({
      color: '#e0f2fe', emissive: '#67e8f9', emissiveIntensity: 2.2, roughness: 0.15, metalness: 0.6,
    })
  )
  tracer = new THREE.Mesh(tracerGeo, tracerMat)
  tracer.visible = false
  root.add(tracer)
  followT.value = layout.value?.stations[0]?.t ?? 0
  followIdx.value = 0
  followDwell = 0

  ready.value = true
  frameCamera('overview', true)
  applyUrlFocus()
}

/* ---------------- 副驾标记 ----------------
   副驾给出的每个动作都要在场景里"落地"：只回一段文字的工作台，用户看不出
   自己问的东西到底在哪。这里做的是最小可用的空间标记——脉冲环 + 光柱，
   颜色跟告警级别走（error 红 / warn 橙 / info 青），不用改机台本身的材质，
   避免把"真实状态色"和"临时高亮"混成一个色系。 */

type MarkLevel = 'error' | 'warn' | 'info'
const MARK_COLOR: Record<MarkLevel, string> = {
  error: '#fb7185',
  warn: '#fbbf24',
  info: '#38bdf8',
}
const MARK_RGB: Record<MarkLevel, [number, number, number]> = {
  error: [251, 113, 133],
  warn: [251, 191, 36],
  info: [56, 189, 248],
}

/* 分区名 → 设备组前缀。两个名字体系是历史原因：
   分区是工艺语义（etch 刻蚀区），机台码是资产语义（ETCH-01）。
   副驾想吃掉带区名的问句（"刻蚀区怎么样"）就得能双向对齐。 */
const KIND_TO_GROUP: Record<string, string> = {
  litho: 'LITHO', etch: 'ETCH', depo: 'DEPO', implant: 'IMPL',
  cmp: 'CMP', clean: 'CLEAN', metro: 'METRO',
}

const markInfo = ref<{ label: string; level: MarkLevel; count: number; codes: string[] } | null>(null)

function disposeGroup(g: THREE.Group | null) {
  if (!g) return
  g.traverse((o) => {
    const mesh = o as THREE.Mesh
    mesh.geometry?.dispose()
    const mat = mesh.material as THREE.Material | THREE.Material[] | undefined
    const list = Array.isArray(mat) ? mat : mat ? [mat] : []
    for (const m of list) {
      const withMap = m as THREE.Material & { map?: THREE.Texture | null }
      withMap.map?.dispose()
      m.dispose()
    }
  })
  g.parent?.remove(g)
}

function clearMarks() {
  markRings.length = 0
  markBeams.length = 0
  markTips.length = 0
  if (markGroup) {
    disposeGroup(markGroup)
    markGroup = null
  }
  markInfo.value = null
}

function ensureMarkGroup() {
  if (!root) return null
  if (!markGroup) {
    markGroup = new THREE.Group()
    root.add(markGroup)
  }
  return markGroup
}

/* 标记的视觉预算：环细、柱窄、可加色叠加且透明度很低。
   第一版用宽光锥 + 0.5 不透明度铺满整个工位，结果标记把机台和批次全糊住了——
   标记是"注记"，不是"遮罩"，它必须比它标注的物体更弱。
   但太弱也不行：全景视角下 2 米宽的环在 1600px 屏上只剩 3 个像素，
   所以"弱"靠的是低不透明度与加色混合，不靠细——环要够宽、柱顶要有实体标头。 */
function addMark(pos: THREE.Vector3, level: MarkLevel, radius = 3.1, poleH = 8, text = '') {
  const g = ensureMarkGroup()
  if (!g) return
  const c = new THREE.Color(MARK_COLOR[level])
  const rgb = MARK_RGB[level]

  const ringGeo = new THREE.RingGeometry(radius * 0.74, radius, 48)
  const ringMat = new THREE.MeshBasicMaterial({
    color: c, transparent: true, opacity: 0.95, side: THREE.DoubleSide, depthWrite: false,
  })
  const ring = new THREE.Mesh(ringGeo, ringMat)
  ring.rotation.x = -Math.PI / 2
  ring.position.set(pos.x, 0.09, pos.z)
  g.add(ring)
  markRings.push({ mesh: ring, phase: Math.random() * Math.PI * 2, base: 1 })

  // 细柱：顶端透明、底端微亮，作用是"远远就能定位"，不是照亮整个工位
  const beamGeo = new THREE.CylinderGeometry(radius * 0.07, radius * 0.18, poleH, 14, 1, true)
  const colors: number[] = []
  const posAttr = beamGeo.attributes.position
  for (let i = 0; i < posAttr.count; i++) {
    const y = posAttr.getY(i)
    const t = (y + poleH / 2) / poleH // 0 底部 → 1 顶部
    const a = Math.pow(1 - t, 1.8) * 0.9
    colors.push((rgb[0] / 255) * a, (rgb[1] / 255) * a, (rgb[2] / 255) * a)
  }
  beamGeo.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3))
  const beamMat = new THREE.MeshBasicMaterial({
    vertexColors: true, transparent: true, opacity: 0.3,
    blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide,
  })
  const beam = new THREE.Mesh(beamGeo, beamMat)
  beam.position.set(pos.x, poleH / 2 + 0.1, pos.z)
  g.add(beam)
  markBeams.push({ mesh: beam, phase: Math.random() * Math.PI * 2 })

  // 顶端的菱形标头：环与柱都是贴地/贴物的东西，缩到全景会消失；
  // 一个悬空的实体标记让"这里被圈了"在任何缩放下都成立。
  const tipGeo = new THREE.OctahedronGeometry(Math.max(0.45, radius * 0.2))
  const tipMat = new THREE.MeshBasicMaterial({
    color: c, transparent: true, opacity: 0.9,
    blending: THREE.AdditiveBlending, depthWrite: false,
  })
  const tip = new THREE.Mesh(tipGeo, tipMat)
  tip.position.set(pos.x, poleH + 0.35, pos.z)
  g.add(tip)
  markTips.push({ mesh: tip, phase: Math.random() * Math.PI * 2, base: poleH + 0.35 })
}

/** 标记旁的对象名：全景下环只有几像素，光有形状认不出是"哪一台"，
    所以每个落点都挂一枚永远朝向相机的文字牌。 */
function addMarkLabel(pos: THREE.Vector3, text: string, level: MarkLevel, y: number) {
  const g = ensureMarkGroup()
  if (!g || !text) return
  const size = 34
  const pad = 10
  const c = document.createElement('canvas')
  const ctx = c.getContext('2d')!
  ctx.font = `700 ${size}px "PingFang SC", "Microsoft YaHei", sans-serif`
  c.width = Math.ceil(ctx.measureText(text).width) + pad * 2
  c.height = size + pad * 1.6
  const g2 = c.getContext('2d')!
  g2.font = `700 ${size}px "PingFang SC", "Microsoft YaHei", sans-serif`
  g2.fillStyle = 'rgba(4,10,18,.82)'
  g2.strokeStyle = MARK_COLOR[level]
  g2.lineWidth = 3
  const r = 8
  g2.beginPath()
  g2.moveTo(r, 1.5)
  g2.arcTo(c.width - 1.5, 1.5, c.width - 1.5, c.height - 1.5, r)
  g2.arcTo(c.width - 1.5, c.height - 1.5, 1.5, c.height - 1.5, r)
  g2.arcTo(1.5, c.height - 1.5, 1.5, 1.5, r)
  g2.arcTo(1.5, 1.5, c.width - 1.5, 1.5, r)
  g2.closePath()
  g2.fill()
  g2.stroke()
  g2.fillStyle = '#eaf6ff'
  g2.textBaseline = 'middle'
  g2.fillText(text, pad, c.height / 2 + 1)

  const tex = new THREE.CanvasTexture(c)
  tex.colorSpace = THREE.SRGBColorSpace
  const mat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false, depthTest: false })
  const sp = new THREE.Sprite(mat)
  const s = 0.021
  sp.scale.set(c.width * s, c.height * s, 1)
  sp.position.set(pos.x, y, pos.z)
  // depthTest=false 让标签永远可见：被机台挡住的名字等于没写
  sp.renderOrder = 999
  g.add(sp)
}

/** 副驾下发的高亮：tools 用机台坐标，steps 用工位坐标，lots 用批次方块坐标。
 *  三类都击中同一个 group，视觉上是一层"影响面"，而不是三套样式。
 *  additive=true 时在已有标记上追加（后台把「影响面」和「热批」拆成两条 op，
 *  后者不能把前者擦掉——那正是"只标了最不重要的那个"的经典翻车）。 */
function highlight(
  payload: {
    tools?: string[]
    steps?: string[]
    lots?: string[]
    level?: MarkLevel
    label?: string
  },
  additive = false,
  autoFrame = true
) {
  if (!additive) clearMarks()
  const level: MarkLevel = payload.level === 'error' || payload.level === 'warn' ? payload.level : 'info'
  let n = 0
  const pts: THREE.Vector3[] = []
  // 记下命中的对象码：图例上直接列"ETCH-01/02/03"比只写"3 处"有用得多，
  // 而且副驾回答里提到的名字和场景里被圈的对象就此对上了。
  const codes: string[] = []
  for (const code of payload.tools ?? []) {
    const p = toolPos.get(code)
    if (p) {
      // 机台本体 2.7 宽，环压到 2.0 正好贴着底座，不盖住机身标签
      addMark(p, level, 2.0, 6.4)
      pts.push(p)
      codes.push(code)
      n++
    }
  }
  const sp = layout.value?.stepPos
  for (const code of payload.steps ?? []) {
    const p = sp?.get(code)
    if (p) {
      const v = new THREE.Vector3(p.x, 0, p.z)
      addMark(v, level, 1.9, 5.2)
      pts.push(v)
      codes.push(code)
      n++
    }
  }
  // 批次方块只有 0.58，但环收到 0.5 在全景下等于不存在——批次是"最具体的那层答案"，
  // 所以环放大到 1.3 并抬高标头，让它压住方块周边而不是盖住方块本身
  for (const no of payload.lots ?? []) {
    const p = lotPos.get(no)
    if (p) {
      addMark(p, level, 1.3, 4.2)
      pts.push(p)
      codes.push(no)
      n++
    }
  }
  if (n > 0) {
    const prev = additive ? (markInfo.value?.count ?? 0) : 0
    const prevCodes = additive ? markInfo.value?.codes ?? [] : []
    // 叠加时保留第一条的标题与最重级别：主标记是「停机影响面」，追加的「热批」只是补丁，
    // 让补丁改掉标题，用户会以为这回只标了热批。
    const rank: Record<MarkLevel, number> = { info: 0, warn: 1, error: 2 }
    const keptLevel =
      additive && markInfo.value && rank[markInfo.value.level] >= rank[level] ? markInfo.value.level : level
    markInfo.value = {
      label: additive ? markInfo.value?.label || payload.label || '' : payload.label || '',
      level: keptLevel,
      count: prev + n,
      // 去重：后端可能先 highlight 前三台、再补一条"其中某台是瓶颈"，
      // 同一台机被标两次时图例会列成 "DEPO-01 · ETCH-01 · ... · DEPO-01"，看着像标了 3 处其实是 2 处
      codes: Array.from(new Set([...prevCodes, ...codes])).slice(0, 12),
    }
    autoFit = false
    // 单点标记也要取景：只标一台机台时跳过取景，镜头会留在上一次的位置，
    // 用户看到的是"圈了一个自己没看见的点"
    if (autoFrame && !additive && pts.length) framePoints(pts)
  }
}

/** 把标记的包围盒装进画面：影响面常常横跨几道工步，
    只怼近一台机台会让用户看不见"还有哪些地方也被波及"。 */
function framePoints(pts: THREE.Vector3[]) {
  if (!camera || !controls || pts.length === 0) return
  const box = new THREE.Box3().setFromPoints(pts)
  const c = box.getCenter(new THREE.Vector3())
  const r = Math.max(6, box.getSize(new THREE.Vector3()).length() / 2)
  // 单点（r 兜底为 6）时给一个固定观察距离，别把镜头怼到机台面上；
  // 多点时按包围盒算距离，保证一圈标记全部进画面
  const dist = pts.length === 1 ? 34 : Math.min(190, r / Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2) + r * 0.9)
  camTween = {
    from: camera.position.clone(),
    to: new THREE.Vector3(c.x, Math.min(120, dist * 0.78), c.z + dist * 0.62),
    fromT: controls.target.clone(),
    toT: new THREE.Vector3(c.x, 1, c.z),
    t: 0,
  }
}

/** 分区级查看：镜头推到该区，并把区内每台机台圈一遍。
    只移动镜头的话，用户落地后仍然要自己在几十台机台里找"刚才说的是哪几台"。 */
function markZone(kind: string, level: MarkLevel = 'info') {
  const zone = layout.value?.zones.find((z) => z.kind === kind)
  if (!zone) return false
  const codes = zone.tools.map((t) => t.code)
  if (!codes.length) return false
  highlight({ tools: codes, level, label: `${zone.name} ${codes.length} 台` })
  return true
}

/** 把镜头推到某台机台。focusZone 只管分区，机台级下钻要单独算距离。 */
function focusTool(code: string) {
  const p = toolPos.get(code)
  if (!p || !camera || !controls) return
  frameCamera('overview', false)
  camTween = {
    from: camera.position.clone(),
    to: new THREE.Vector3(p.x + 20, 17, p.z + 24),
    fromT: controls.target.clone(),
    toT: new THREE.Vector3(p.x, 2, p.z),
    t: 0,
  }
}

/** 统一入口：副驾的 camera 动作可能有 target 是分区 kind，也可能是机台码。 */
function focusOn(mode: string, target?: string) {
  // 副驾接管镜头时关掉自动巡游：否则镜头刚落位，下一帧又被自动旋转拖走，
  // 用户会以为"它只是随便转了一下"。
  autoRotate.value = false
  if (mode === 'overview') {
    autoFit = true
    frameCamera('overview')
    return
  }
  if (mode === 'top') {
    frameCamera('top')
    return
  }
  const t = target ?? ''
  if (mode === 'tool' || toolPos.has(t)) {
    focusTool(t)
    return
  }
  const zone = layout.value?.zones.find((z) => z.kind === t)
  if (zone) {
    frameCamera(zone.kind)
    return
  }
  // 模型有时把机台码塞进 zone 模式：先试机台，再退回全景，别把用户扔在黑屏里
  if (toolPos.has(t)) focusTool(t)
  else frameCamera('overview')
}

function selectToolByCode(code: string | null) {
  if (!code) {
    selected.value = null
    return
  }
  const t = props.data?.tools.find((x) => x.code === code) ?? null
  selected.value = t
  // 深链 ?tool=ETCH-03 / 副驾 op=select 都会走到这里：
  // 选中一个东西却不把它带到眼前，等于没选中
  if (t) focusTool(code)
}

/** 场景建好后按 URL 参数恢复现场：?tool=ETCH-03 直接开到那台机台。
    分享一个"某台机器长这样"的链接，比让人自己在三维场景里找要靠谱。 */
function applyUrlFocus() {
  const p = new URLSearchParams(location.search)
  const code = p.get('tool')
  if (code) selectToolByCode(code.toUpperCase())
  // ?follow=1 直接进跟批回放：演示和截图都要能一键进到那个状态，
  // 不然每次都得手点按钮，还容易点到别的按钮上
  if (p.get('follow') === '1') toggleFollow()
}

/* ---------------- 相机 ---------------- */

const OVERVIEW_PITCH = 0.94

function frameCamera(mode: 'overview' | 'top' | string, instant = false) {
  if (!camera || !controls || !layout.value) return
  const { bounds, center, zones } = layout.value
  const spanX = bounds.maxX - bounds.minX
  const spanZ = bounds.maxZ - bounds.minZ

  let pos: THREE.Vector3
  let target: THREE.Vector3

  if (mode === 'overview') {
    // 之前用"跨度 / tan(fov)"反算距离，斜俯视下必然偏——近端（+z）的投影比远端放大得多，
    // 按平均进深估出来的距离会让近处那片区溢出画面。改成真的投影一次：
    // 把包围盒 8 个角投到 NDC，二分找到"刚好全进画面"的距离。
    const pitch = OVERVIEW_PITCH
    const targetY = 1.5
    const probe = new THREE.PerspectiveCamera(camera.fov, camera.aspect || 1.6, 0.5, 6000)
    const corners: THREE.Vector3[] = []
    for (const cx of [bounds.minX, bounds.maxX]) {
      for (const cz of [bounds.minZ, bounds.maxZ]) {
        for (const cy of [0, 7.4]) corners.push(new THREE.Vector3(cx, cy, cz))
      }
    }
    const margin = 0.99
    const at = (d: number) => {
      probe.position.set(center.x, d * Math.sin(pitch), center.z + d * Math.cos(pitch))
      probe.lookAt(new THREE.Vector3(center.x, targetY, center.z))
      probe.updateMatrixWorld(true)
      let worst = 0
      for (const c of corners) {
        const p = c.clone().project(probe)
        worst = Math.max(worst, Math.abs(p.x), Math.abs(p.y))
      }
      return worst
    }
    let lo = 12
    let hi = 420
    for (let i = 0; i < 24; i++) {
      const mid = (lo + hi) / 2
      if (at(mid) <= margin) hi = mid
      else lo = mid
    }
    const dist = hi
    pos = new THREE.Vector3(
      center.x,
      dist * Math.sin(pitch),
      center.z + dist * Math.cos(pitch)
    )
    target = new THREE.Vector3(center.x, targetY, center.z)
  } else if (mode === 'top') {
    const dist = Math.max(spanX, spanZ) * 1.02
    pos = new THREE.Vector3(center.x, dist, center.z + 0.01)
    target = new THREE.Vector3(center.x, 0, center.z)
  } else {
    const z = zones.find((v) => v.kind === mode)
    if (!z) return
    pos = new THREE.Vector3(z.center.x, 30, z.center.z + 34)
    target = new THREE.Vector3(z.center.x, 1, z.center.z)
  }

  if (instant) {
    camera.position.copy(pos)
    controls.target.copy(target)
    controls.update()
    return
  }
  camTween = {
    from: camera.position.clone(),
    to: pos,
    fromT: controls.target.clone(),
    toT: target,
    t: 0,
  }
}

/* ---------------- 交互 ---------------- */

const raycaster = new THREE.Raycaster()
const pointer = new THREE.Vector2()
let downAt = { x: 0, y: 0, t: 0 }

function toPointer(ev: PointerEvent) {
  const el = canvasHost.value
  if (!el) return
  const r = el.getBoundingClientRect()
  pointer.x = ((ev.clientX - r.left) / r.width) * 2 - 1
  pointer.y = -((ev.clientY - r.top) / r.height) * 2 + 1
}

function pickTool(ev: PointerEvent): TwinTool | null {
  if (!camera || !root || !props.data) return null
  toPointer(ev)
  raycaster.setFromCamera(pointer, camera)
  // 设备现在是嵌套的 group（机身/腔体/机械臂都在里面），必须递归才取得到零件。
  // 为了不让后面插进来的驻留层（标记环/批次方块）被点中，只把有 code 的设备树交给 ray：
  // 对每个命中点向上找它所属的设备 group，拿 group 的 code。
  const hits = raycaster.intersectObjects(root.children, true)
  for (const h of hits) {
    let node: THREE.Object3D | null = h.object
    let code: string | undefined
    while (node) {
      if (node.userData?.kind === 'tool' && node.userData?.code) {
        code = node.userData.code as string
        break
      }
      node = node.parent
    }
    if (!code) {
      const wp = h.object.getWorldPosition(new THREE.Vector3())
      let best = ''
      let bestD = 3.4
      for (const [c, p] of toolPos) {
        const d = Math.hypot(p.x - wp.x, p.z - wp.z)
        if (d < bestD) {
          bestD = d
          best = c
        }
      }
      code = best
    }
    if (code) return props.data.tools.find((t) => t.code === code) ?? null
  }
  return null
}

function onPointerMove(ev: PointerEvent) {
  const t = pickTool(ev)
  hoverCode.value = t?.code ?? ''
  if (canvasHost.value) canvasHost.value.style.cursor = t ? 'pointer' : 'grab'
}

function onPointerDown(ev: PointerEvent) {
  downAt = { x: ev.clientX, y: ev.clientY, t: performance.now() }
}

function onPointerUp(ev: PointerEvent) {
  const moved = Math.hypot(ev.clientX - downAt.x, ev.clientY - downAt.y)
  if (moved > 6 || performance.now() - downAt.t > 500) return
  // 点机台只开侧栏，不动相机：巡检时镜头被拽走会让人丢失方位感，
  // 想聚焦某个区用左侧的区名按钮。
  selected.value = pickTool(ev)
}

function onKey(ev: KeyboardEvent) {
  if (ev.key === 'Escape') selected.value = null
}

/* ---------------- 渲染循环 ---------------- */

function loop() {
  raf = requestAnimationFrame(loop)
  if (!renderer || !scene || !camera || !controls) return
  if (document.hidden) return

  const t = performance.now()
  const dt = Math.min((t - lastT) / 1000, 0.05)
  lastT = t
  const now = t / 1000

  // 相机补间
  if (camTween) {
    camTween.t = Math.min(1, camTween.t + dt * 2.4)
    const e = 1 - Math.pow(1 - camTween.t, 3)
    camera.position.lerpVectors(camTween.from, camTween.to, e)
    controls.target.lerpVectors(camTween.fromT, camTween.toT, e)
    if (camTween.t >= 1) camTween = null
  }

  controls.autoRotate = autoRotate.value && !selected.value
  controls.update()


  /* 机器动作：状态不同，动法就不同。
     run —— EFEM 机械臂完整跑一个取放周期（伸臂取片 → 转身 → 送入腔口 → 回位），
            晶圆在"送进腔口"那一刻隐藏，等于被吃进去了；腔体辉光 = 正在加工。
     setup —— 臂只做对位小幅摆动，转盘慢走，表示在换程序而不是在产出。
     pm   —— 全静止，琥珀灯慢闪。
     down —— 全静止，红灯高频闪 + 整台轻微抖动（故障态不该看起来像关机）。
     idle —— 一切静止，灯不亮。
     角度用 now 直接算而不是累加 dt：这样从 run 切到别的状态再切回来，
     臂不会因为累加了两个周期的角度而乱飘。 */
  for (const mc of machines) {
    const running = mc.state === 'run'
    const setting = mc.state === 'setup'
    const sel = selected.value?.code === mc.code
    const ph = mc.phase

    if (running) {
      // 一个 4 秒周期：0-1 伸出去、1-1.6 转身、1.6-2.2 进腔、2.2-4 回位
      const cyc = ((now + ph) % 4) / 4
      let reach: number
      let yaw: number
      let sendIn: number
      if (cyc < 0.25) {
        const k = cyc / 0.25
        reach = k
        yaw = 0
        sendIn = 0
      } else if (cyc < 0.4) {
        const k = (cyc - 0.25) / 0.15
        reach = 1
        yaw = k * 1.5
        sendIn = 0
      } else if (cyc < 0.55) {
        const k = (cyc - 0.4) / 0.15
        reach = 1 - k * 0.55
        yaw = 1.5
        sendIn = k
      } else {
        const k = (cyc - 0.55) / 0.45
        reach = 0.45 * (1 - k)
        yaw = 1.5 * (1 - Math.min(1, k * 1.4))
        sendIn = 0
      }
      if (mc.shoulder) {
        mc.shoulder.rotation.y = mc.sweep.a0 + (mc.sweep.a1 - mc.sweep.a0) * yaw
        mc.elbow!.rotation.y = mc.sweep.b0 + (mc.sweep.b1 - mc.sweep.b0) * reach
        mc.wrist!.rotation.y = -yaw * 0.35
      }
      // 晶圆在送入/取出那一段不显示：视觉上等于"片子已经进了腔"
      if (mc.wafer) mc.wafer.visible = sendIn < 0.6

      mc.glowMat.emissiveIntensity = 0.55 + Math.abs(Math.sin(now * 2.6 + ph)) * 0.8
      for (let i = 0; i < mc.chamberMats.length; i++) {
        mc.chamberMats[i].emissiveIntensity =
          0.35 + Math.abs(Math.sin(now * 3.4 + ph + i * 1.6)) * 0.95
      }
      if (mc.chuck) mc.chuck.rotation.y += dt * 2.6
      if (mc.platen) mc.platen.rotation.y += dt * 1.4
      mc.portMat.emissiveIntensity = 0.4 + Math.abs(Math.sin(now * 1.5 + ph)) * 0.6
      mc.beaconMat.emissiveIntensity = 1.1
    } else if (setting) {
      // 换型：臂小幅度对位摆动，看得出"在准备"但没在产出
      const wob = Math.sin(now * 1.1 + ph)
      if (mc.shoulder) {
        mc.shoulder.rotation.y = mc.sweep.a0 + wob * 0.18
        mc.elbow!.rotation.y = mc.sweep.b0 + wob * 0.22
      }
      if (mc.wafer) mc.wafer.visible = true
      if (mc.chuck) mc.chuck.rotation.y += dt * 0.5
      if (mc.platen) mc.platen.rotation.y += dt * 0.4
      mc.glowMat.emissiveIntensity = 0.26
      mc.chamberMats.forEach((m) => (m.emissiveIntensity = 0.28))
      mc.portMat.emissiveIntensity = 0.5
      mc.beaconMat.emissiveIntensity = 0.7
    } else {
      // pm / down / idle：臂停在原位，别再转
      if (mc.wafer) mc.wafer.visible = true
      mc.glowMat.emissiveIntensity = mc.state === 'pm' ? 0.35 : 0.06
      mc.chamberMats.forEach((m) => (m.emissiveIntensity = mc.state === 'pm' ? 0.3 : 0.05))
      mc.portMat.emissiveIntensity = 0.16
      if (mc.state === 'down') {
        mc.beaconMat.emissiveIntensity = 0.25 + Math.abs(Math.sin(now * 4.2 + ph)) * 2.4
        // 停机不是"静物"：整台微幅高频抖动，表示这是故障态而不是电源关了
        mc.group.position.x = Math.sin(now * 26 + ph) * 0.035
      } else if (mc.state === 'pm') {
        mc.beaconMat.emissiveIntensity = 0.5 + Math.abs(Math.sin(now * 1.1 + ph)) * 1.1
        mc.group.position.x = 0
      } else {
        mc.beaconMat.emissiveIntensity = 0.22
        mc.group.position.x = 0
      }
    }

    // 选中高亮：不换颜色（颜色是设备真实状态，不能被选中态覆盖），
    // 只把自发光抬起来做呼吸，眼睛跟着亮的那个走
    const base = running ? 0.14 : mc.state === 'down' ? 0.06 : mc.state === 'setup' ? 0.11 : 0.08
    const glow = sel ? 0.95 + Math.abs(Math.sin(now * 3.4)) * 1.1 : base
    for (const m of mc.bodyMats) m.emissiveIntensity = glow
    if (running && !sel) {
      for (const m of mc.bodyMats) m.emissiveIntensity = base + Math.abs(Math.sin(now * 1.6 + ph)) * 0.05
    }
  }

  // 副驾脉冲环：相位错开，避免多个标记一起呼吸像频闪
  for (const r of markRings) {
    const s = 1 + Math.sin(now * 2.6 + r.phase) * 0.14
    r.mesh.scale.setScalar(s)
    ;(r.mesh.material as THREE.MeshBasicMaterial).opacity = 0.45 + Math.abs(Math.sin(now * 2.6 + r.phase)) * 0.45
  }
  for (const b of markBeams) {
    ;(b.mesh.material as THREE.MeshBasicMaterial).opacity = 0.32 + Math.abs(Math.sin(now * 1.7 + b.phase)) * 0.28
  }
  // 顶端标头做轻微上下浮动 + 自转，等于给每个落点加了个"信标"，
  // 全景下环只剩几个像素时，靠它把视线勾过去
  for (const t of markTips) {
    // 写死基线高度再叠加正弦，避免每帧累加把标头漂走
    t.mesh.position.y = t.base + Math.sin(now * 2.2 + t.phase) * 0.5
    t.mesh.rotation.y = now * 0.9 + t.phase
  }

  // 传送带在动：贴图滚 + 滚筒转
  if (belt) belt.tick(now, dt)

  // 跟批时收起分区路牌：镜头贴着产线走时，一块四十号的路牌会糊住半屏
  for (const zl of zoneLabels) zl.visible = !followOn.value

  // 跟批：光标一段一段地推进——到站停一下再走，才看得出"在加工"
  if (followOn.value && belt && tracer) {
    const sts = layout.value?.stations ?? []
    const cur = sts[followIdx.value]
    const next = sts[Math.min(followIdx.value + 1, sts.length - 1)] ?? cur
    const segA = cur?.t ?? 0
    const segB = next && next !== cur ? next.t : 1
    if (followDwell > 0) {
      followDwell -= dt * followSpeed.value
    } else if (segB > segA + 1e-4) {
      // 每段固定 1.2 秒走完，不管这段在场景里是长是短——
      // 按真实弧长匀速的话，跨区的长段要等十几秒，短段一闪而过，读者跟不上字幕
      const span = Math.max(0.004, segB - segA)
      followT.value = Math.min(segB, followT.value + (span * dt * followSpeed.value) / 1.2)
      if (followT.value >= segB - 1e-4) {
        followIdx.value = Math.min(followIdx.value + 1, Math.max(0, sts.length - 1))
        followDwell = 1.0 / Math.max(0.5, followSpeed.value)
        if (followIdx.value >= sts.length - 1) followT.value = 0.999
      }
    } else {
      followT.value = (followT.value + dt * 0.02 * followSpeed.value) % 1
      followIdx.value = 0
    }
    const p = belt.curve.getPointAt(followT.value)
    tracer.position.set(p.x, p.y + 0.32, p.z)
    tracer.rotation.y = now * 1.4
    // 跟批的取景是"一段带子 + 正在经过的区"，不是整个厂：
    // 站得太高就只剩一张俯视图，看不出"哪台机在加工"
    controls.target.lerp(new THREE.Vector3(p.x, 2.6, p.z), Math.min(1, dt * 2.4))
    const want = new THREE.Vector3(p.x + 15, 21, p.z + 24)
    camera.position.lerp(want, Math.min(1, dt * 1.6))
  }

  // 批次上下浮动
  if (lotGroup) {
    for (const child of lotGroup.children) {
      const ud = child.userData
      if (typeof ud.baseY === 'number') {
        child.position.y = ud.baseY + Math.sin(now * 1.6 + ud.phase) * 0.12
        child.rotation.y = now * 0.6 + ud.phase
      }
    }
  }

  renderer.render(scene, camera)

  // 帧率兜底：连续低帧率就降一档画质，而不是让大屏卡成幻灯片
  frames++
  fpsClock += dt
  if (fpsClock >= 1) {
    fps.value = Math.round(frames / fpsClock)
    if (!degraded && fps.value > 0 && fps.value < 24) {
      degraded = true
      renderer.setPixelRatio(1)
      if (scene.fog) scene.fog = null
    }
    frames = 0
    fpsClock = 0
  }
}

function resize() {
  const el = canvasHost.value
  if (!el || !renderer || !camera) return
  const w = el.clientWidth
  const h = el.clientHeight
  if (w === 0 || h === 0) return
  renderer.setSize(w, h, false)
  camera.aspect = w / h
  camera.updateProjectionMatrix()
  // 首次布局时容器可能还是 0 或极窄的中间态，取景会算错；
  // 等尺寸稳定到合理范围后再按真实宽高重取景，避免相机被推到场景外
  if (autoFit && layout.value && w >= 320 && h >= 240) frameCamera('overview', true)
}

/* ---------------- 生命周期 ---------------- */

onMounted(() => {
  const el = canvasHost.value
  if (!el) return

  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: 'high-performance' })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
  renderer.setClearColor(0x050a12, 1)
  renderer.domElement.style.display = 'block'
  renderer.domElement.style.width = '100%'
  renderer.domElement.style.height = '100%'
  el.appendChild(renderer.domElement)

  scene = new THREE.Scene()
  scene.fog = new THREE.Fog(0x050a12, 160, 420)

  camera = new THREE.PerspectiveCamera(46, 1, 0.5, 1200)
  camera.position.set(0, 110, 120)

  controls = new OrbitControls(camera, renderer.domElement)
  controls.addEventListener('start', () => {
    autoFit = false
  })
  controls.enableDamping = true
  controls.dampingFactor = 0.07
  controls.maxPolarAngle = Math.PI * 0.46
  controls.minDistance = 26
  controls.maxDistance = 340
  controls.autoRotateSpeed = 0.45

  scene.add(new THREE.HemisphereLight(0x9ec6ff, 0x0a1420, 0.85))
  const key = new THREE.DirectionalLight(0xffffff, 1.45)
  key.position.set(60, 120, 50)
  scene.add(key)
  const fill = new THREE.DirectionalLight(0x4f7fbf, 0.7)
  fill.position.set(-70, 60, -60)
  scene.add(fill)

  // 环境反射：金属材质没有环境贴图就只能反射"什么都没有"，看起来永远是一块暗塑料。
  // RoomEnvironment 是 three 自带的一张程序化室内光照，拿来做 IBL 成本极低，
  // 机柜的高光、不锈钢立柱的冷色边缘全靠它。
  const pmrem = new THREE.PMREMGenerator(renderer)
  pmrem.compileEquirectangularShader()
  envRT = pmrem.fromScene(new RoomEnvironment(), 0.04)
  scene.environment = envRT.texture
  scene.environmentIntensity = 0.62
  pmrem.dispose()

  ro = new ResizeObserver(resize)
  ro.observe(el)
  el.addEventListener('pointermove', onPointerMove)
  el.addEventListener('pointerdown', onPointerDown)
  el.addEventListener('pointerup', onPointerUp)
  window.addEventListener('keydown', onKey)

  resize()
  // root 由 clearScene 创建；挂载时必须先建一次，否则 buildScene 会因为没有挂载点直接返回
  clearScene()
  if (props.data) buildScene(props.data)
  lastT = performance.now()
  loop()
})

onBeforeUnmount(() => {
  cancelAnimationFrame(raf)
  ro?.disconnect()
  const el = canvasHost.value
  el?.removeEventListener('pointermove', onPointerMove)
  el?.removeEventListener('pointerdown', onPointerDown)
  el?.removeEventListener('pointerup', onPointerUp)
  window.removeEventListener('keydown', onKey)
  clearScene()
  controls?.dispose()
  renderer?.dispose()
  envRT?.dispose()
  envRT = null
  if (renderer?.domElement.parentElement) {
    renderer.domElement.parentElement.removeChild(renderer.domElement)
  }
  renderer = null
  scene = null
  camera = null
  controls = null
  root = null
})

watch(
  () => props.data,
  (d) => {
    if (d && scene && root) buildScene(d)
  }
)

function focusZone(kind: string) {
  frameCamera(kind)
}
function resetView() {
  selected.value = null
  autoFit = true
  clearMarks()
  frameCamera('overview')
}
function toggleRotate() {
  autoRotate.value = !autoRotate.value
}

defineExpose({
  focusZone,
  resetView,
  toggleRotate,
  // 以下为副驾接口：ops DSL 落到场景的唯一通道
  focusOn,
  focusTool,
  highlight,
  selectToolByCode,
  clearMarks,
  toggleFollow,
})
</script>

<template>
  <div class="twin" ref="host">
    <div class="twin-canvas" ref="canvasHost"></div>

    <!-- 悬停机台提示：鼠标扫过时先给身份，点下去才是下钻。
         没有悬停反馈的三维场景，用户不知道哪些物体是可交互的。 -->
    <div v-if="hoverTool && !selected" class="twin-hover" :class="hoverTool.state">
      <b>{{ hoverTool.code }}</b>
      <span>{{ hoverTool.name }}</span>
      <em>{{ STATE_TEXT[hoverTool.state] || hoverTool.state }} · {{ hoverTool.utilization.toFixed(1) }}%</em>
    </div>

    <!-- 顶部 KPI 带 -->
    <div class="twin-hud">
      <div class="hud-title">
        <span class="hud-dot"></span>
        {{ data?.route.name || '—' }}
        <span class="hud-tech">{{ data?.route.tech_node }}</span>
        <span class="hud-scope">指标为全厂口径 · 场景内批次为该路线在制</span>
      </div>
      <div class="hud-kpis">
        <div v-for="k in kpiRows" :key="k.label" class="hud-kpi">
          <b>{{ k.value }}</b><i>{{ k.unit }}</i>
          <span>{{ k.label }}</span>
        </div>
      </div>
    </div>

    <!-- 视角控制 -->
    <div class="twin-tools">
      <button :class="{ on: autoRotate }" @click="toggleRotate">自动巡游</button>
      <button @click="resetView">全景</button>
      <button @click="frameCamera('top')">俯视</button>
      <button :class="{ on: followOn }" @click="toggleFollow">跟批回放</button>
      <button
        v-for="z in data?.zones.filter((v) => v.active)"
        :key="z.kind"
        @click="frameCamera(z.kind)"
      >
        {{ z.name }}
      </button>
    </div>

    <!-- 跟批回放的字幕条：告诉用户"现在走到哪一道工序"。
         没有这条字幕，光看一颗晶圆在带上跑，读不出它对应哪一步。 -->
    <!-- 顶部工艺泳道：把"第 1 道 → 第 16 道"直接画成一条带子。
         三维场景说明"东西在哪"，这条泳道说明"流程走到哪"——
         两个问题都要回答，缺一个用户就得自己拼。 -->
    <div class="twin-flow">
      <div
        v-for="s in data?.steps || []"
        :key="s.code"
        class="fl-step"
        :class="[s.status, { now: followOn && followStation?.seq === s.seq }]"
        :title="`第 ${s.seq} 道 ${s.name}（${s.eq_group}）· 在制 ${s.wip} / ${s.wip_cap}`"
        @click="frameCamera(s.kind)"
      >
        <b>{{ s.seq }}</b>
        <span>{{ s.eq_group }}</span>
        <i :style="{ height: Math.min(100, s.ratio * 100) + '%' }"></i>
      </div>
    </div>

    <div v-if="followOn" class="twin-follow">
      <div class="fl-head">
        <b>跟批回放</b>
        <span>{{ followStation ? `第 ${followStation.seq} / ${data?.steps.length} 道` : '—' }}</span>
      </div>
      <div class="fl-code">{{ followStation?.code }} · {{ followStation?.name }}</div>
      <div class="fl-track"><i :style="{ width: (followT * 100).toFixed(1) + '%' }"></i></div>
      <div class="fl-seg">
        <button v-for="sp in [0.5, 1, 2, 4]" :key="sp" :class="{ on: followSpeed === sp }" @click="followSpeed = sp">
          {{ sp }}x
        </button>
      </div>
    </div>

    <!-- 副驾落点图例：告诉用户当前场景里那些脉冲环是谁标上去的。
         列出具体对象码而不是只给个数——"3 处"说不清是哪 3 处，名字能。 -->
    <div v-if="markInfo" class="twin-mark" :class="markInfo.level">
      <span class="mk-dot"></span>
      <b>{{ markInfo.label || (markInfo.level === 'error' ? '风险面' : markInfo.level === 'warn' ? '影响面' : '关注点') }}</b>
      <span class="mk-codes">{{ markInfo.codes.slice(0, 5).join(' · ') }}<i v-if="markInfo.codes.length > 5"> 等 {{ markInfo.codes.length }} 个</i></span>
      <span class="mk-num">{{ markInfo.count }} 处</span>
      <button @click="clearMarks">清除</button>
    </div>

    <!-- 告警条：下钻时让位给侧栏，避免两块浮层叠在一起 -->
    <div v-if="!selected" class="twin-alerts">
      <div v-for="(a, i) in data?.alerts || []" :key="i" class="alert-item" :class="a.level">
        <span class="lv">{{ a.level === 'error' ? '告警' : a.level === 'warn' ? '注意' : '正常' }}</span>
        {{ a.text }}
      </div>
    </div>

    <!-- 机台下钻侧栏 -->
    <transition name="slide">
      <aside v-if="selected" class="twin-panel">
        <button class="panel-close" @click="selected = null">×</button>
        <div class="panel-code">
          {{ selected.code }}
          <span class="panel-live" :class="selected.state">
            <i></i>{{ STATE_TEXT[selected.state] || selected.state }}
          </span>
        </div>
        <h3>{{ selected.name }}</h3>
        <div class="panel-tags">
          <span class="tag">{{ selected.vendor }}</span>
          <span class="tag">{{ selected.chambers }} 腔</span>
          <span class="tag">{{ selected.group }}</span>
        </div>

        <div class="panel-block">
          <div class="panel-label">24h 利用率</div>
          <div class="util-bar">
            <i :style="{ width: selected.utilization + '%', background: selected.utilization > 80 ? '#22c55e' : selected.utilization > 55 ? '#38bdf8' : '#f59e0b' }"></i>
          </div>
          <div class="panel-num">{{ selected.utilization.toFixed(1) }}%</div>
        </div>

        <!-- 状态构成：光看利用率不知道时间去哪了，四段条回答"跑了多久、停了多久" -->
        <div class="panel-block">
          <div class="panel-label">24h 状态构成</div>
          <div class="tk-bar">
            <i v-for="s in toolSplit" :key="s.state" :style="{ flex: s.hours, background: STATE_COLOR[s.state] }" :title="`${STATE_TEXT[s.state]} ${s.hours}h`"></i>
          </div>
          <div class="tk-legend">
            <span v-for="s in toolSplit" :key="s.state">
              <i :style="{ background: STATE_COLOR[s.state] }"></i>{{ STATE_TEXT[s.state] }} {{ s.hours }}h
            </span>
          </div>
        </div>

        <!-- 腔体状态：多腔机台最常被问的就是"哪一腔在跑" -->
        <div class="panel-block">
          <div class="panel-label">腔体状态</div>
          <div class="chambers">
            <div v-for="c in chamberStates" :key="c.name" class="chamber" :class="c.state">
              <b>{{ c.name }}</b>
              <span>{{ c.text }}</span>
              <em>{{ c.rate }}%</em>
            </div>
          </div>
        </div>

        <div class="panel-block">
          <div class="panel-label">本工序在制</div>
          <div class="panel-num">{{ selectedLots.length }} 批 / {{ selectedLots.reduce((s, l) => s + l.wafer_count, 0) }} 片</div>
          <div class="lot-chips">
            <span
              v-for="l in selectedLots.slice(0, 8)"
              :key="l.lot_no"
              class="chip"
              :class="l.priority"
            >{{ l.lot_no }}</span>
          </div>
        </div>

        <div class="panel-tasks">
          <button @click="focusTool(selected.code)">镜头对准</button>
          <button @click="askFromPanel(`把 ${selected.code} 停机 4 小时会怎样`)">停机推演</button>
          <button @click="askFromPanel(`${selected.code} 这台机台现在什么状态`)">问副驾</button>
        </div>

        <p class="panel-note">
          机身运动与信号灯反映设备当前状态；在制批次按工步落位，位置只表达"在哪道工序"，不代表精确坐标。
        </p>
      </aside>
    </transition>

    <div class="twin-foot">
      <span>
        拖拽旋转 · 滚轮缩放 · 点击机台下钻 · 点泳道跳区
        <i class="sep">|</i>
        <b>在制 = 未完工批次片数</b> · 良率 = 良品 die / 总 die
      </span>
      <span class="fps">{{ fps > 0 ? fps + " FPS" : "初始化中" }}</span>
    </div>    <div v-if="!ready" class="twin-loading">场景构建中…</div>
  </div>
</template>
