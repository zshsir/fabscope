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
import type { TwinData, TwinTool } from '../api'
import { buildLayout, lotOffset, GAP_Y, ZONE_D, ZONE_W, type TwinLayout } from '../twin/layout'

const props = defineProps<{ data: TwinData | null }>()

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
let scene: THREE.Scene | null = null
let camera: THREE.PerspectiveCamera | null = null
let controls: OrbitControls | null = null
let root: THREE.Group | null = null
let raf = 0
let ro: ResizeObserver | null = null
let lastT = 0

const toolMeshes = new Map<string, THREE.Mesh>()
const disposables: { dispose: () => void }[] = []
const flowDots: { mesh: THREE.Mesh; t: number }[] = []
let trafficCurve: THREE.CatmullRomCurve3 | null = null
let lotGroup: THREE.Group | null = null
let downTools: THREE.Mesh[] = []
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
  return props.data.lots.filter((l) => l.kind === s.group.toLowerCase())
})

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
  const scale = 0.026
  sp.scale.set(c.width * scale, c.height * scale, 1)
  return sp
}

function clearScene() {
  toolMeshes.clear()
  flowDots.length = 0
  downTools = []
  lotGroup = null
  trafficCurve = null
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
    label.position.set(z.center.x - ZONE_W / 2 + 4.6, 1.15, z.center.z + ZONE_D / 2 + 1.3)
    root.add(label)
  }

  /* 机台 */
  const boxGeo = track(new THREE.BoxGeometry(2.7, 3.0, 2.7))
  const capGeo = track(new THREE.BoxGeometry(2.9, 0.22, 2.9))
  const matCache = new Map<string, THREE.MeshStandardMaterial>()
  const matOf = (state: string) => {
    let m = matCache.get(state)
    if (!m) {
      const c = new THREE.Color(STATE_COLOR[state] ?? '#64748b')
      m = track(
        new THREE.MeshStandardMaterial({
          color: c,
          emissive: c,
          emissiveIntensity: state === 'run' ? 0.42 : 0.2,
          roughness: 0.45,
          metalness: 0.35,
        })
      )
      matCache.set(state, m)
    }
    return m
  }

  for (const z of lay.zones) {
    for (const t of z.tools) {
      const mesh = new THREE.Mesh(boxGeo, matOf(t.state))
      mesh.position.set(t.pos.x, 1.5, t.pos.z)
      mesh.userData = { kind: 'tool', code: t.code }
      root.add(mesh)
      toolMeshes.set(t.code, mesh)

      const cap = new THREE.Mesh(capGeo, matOf(t.state))
      cap.position.set(t.pos.x, 3.12, t.pos.z)
      cap.userData = { kind: 'tool', code: t.code }
      root.add(cap)

      const label = textSprite(t.code, '#9fc4e4', 30, 'rgba(6,14,24,.6)')
      label.position.set(t.pos.x, 4.2, t.pos.z)
      label.scale.multiplyScalar(0.62)
      root.add(label)

      if (t.state === 'down') downTools.push(mesh)
    }
  }

  /* 工位（缓存区）+ 占用率立杆 */
  const bufGeo = track(new THREE.CylinderGeometry(2.0, 2.0, 0.34, 28))
  const barGeo = track(new THREE.BoxGeometry(0.26, 1, 0.26))
  for (const z of lay.zones) {
    for (const s of z.steps) {
      const color = new THREE.Color(STEP_STATUS_COLOR[s.status] ?? '#475569')
      const mat = track(
        new THREE.MeshStandardMaterial({
          color, emissive: color, emissiveIntensity: 0.32, roughness: 0.5, metalness: 0.2,
        })
      )
      const buf = new THREE.Mesh(bufGeo, mat)
      buf.position.set(s.pos.x, 0.34, s.pos.z)
      buf.userData = { kind: 'step', code: s.code }
      root.add(buf)

      const h = Math.max(0.35, Math.min(s.ratio, 1.25) * 2.6)
      const barMat = track(
        new THREE.MeshStandardMaterial({
          color: s.ratio >= 1 ? '#ef4444' : s.ratio >= 0.85 ? '#f59e0b' : '#22d3ee',
          emissive: s.ratio >= 1 ? '#ef4444' : s.ratio >= 0.85 ? '#f59e0b' : '#22d3ee',
          emissiveIntensity: 0.55,
        })
      )
      const bar = new THREE.Mesh(barGeo, barMat)
      bar.scale.y = h
      bar.position.set(s.pos.x + 2.6, h / 2, s.pos.z)
      root.add(bar)

      const label = textSprite(`${s.code} ${(s.ratio * 100).toFixed(0)}%`, '#8fd3ef', 26, 'rgba(6,14,24,.7)')
      label.position.set(s.pos.x, 1.35, s.pos.z + 2.7)
      label.scale.multiplyScalar(0.46)
      root.add(label)
    }
  }

  /* 搬运通道（AMHS 轨道）+ 通道上的物料流
     为什么不画"路线折线"：RT-28LP 的 16 道工序在 7 个区之间往返十几趟，
     一条折线画出来是一团乱麻，读者只会觉得线画坏了。真实 Fab 里物料走的是
     固定的通道网络，所以这里画通道骨架 + 通道上的流动光点，
     把"路线来回穿梭"这件事放到侧栏用一句话说清楚。 */
  const corridorZ = (row: number) => {
    const rowCenter = (row - 0.5) * (ZONE_D + GAP_Y)
    return rowCenter + ZONE_D / 2 + GAP_Y / 2
  }
  const rows = [...new Set(lay.zones.map((z) => z.row))].sort((a, b) => a - b)
  const trafficPts: THREE.Vector3[] = []
  rows.forEach((r, i) => {
    const z = corridorZ(r)
    const x0 = lay.bounds.minX + 1
    const x1 = lay.bounds.maxX - 1
    const ltr = i % 2 === 0
    trafficPts.push(new THREE.Vector3(ltr ? x0 : x1, 0.42, z))
    trafficPts.push(new THREE.Vector3(ltr ? x1 : x0, 0.42, z))
  })
  if (trafficPts.length > 1) {
    const cGeo = track(new THREE.BufferGeometry().setFromPoints(trafficPts))
    const cMat = track(
      new THREE.LineDashedMaterial({
        color: '#4aa3d8', transparent: true, opacity: 0.72, dashSize: 2.6, gapSize: 1.5,
      })
    )
    const corridorLine = new THREE.Line(cGeo, cMat)
    corridorLine.computeLineDistances()
    root.add(corridorLine)

    trafficCurve = new THREE.CatmullRomCurve3(trafficPts, true, 'centripetal')
    const dotGeo = track(new THREE.SphereGeometry(0.32, 8, 8))
    const dotMat = track(
      new THREE.MeshBasicMaterial({ color: '#e0f2fe', transparent: true, opacity: 0.9 })
    )
    const N = 16
    for (let i = 0; i < N; i++) {
      const m = new THREE.Mesh(dotGeo, dotMat)
      root.add(m)
      flowDots.push({ mesh: m, t: i / N })
    }
  }

  /* 批次方块 */
  lotGroup = new THREE.Group()
  root.add(lotGroup)
  const lotGeo = track(new THREE.BoxGeometry(0.58, 0.58, 0.58))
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

  const byStep = new Map<string, number>()
  const totals = new Map<string, number>()
  for (const l of data.lots) totals.set(l.step_code, (totals.get(l.step_code) ?? 0) + 1)
  for (const l of data.lots) {
    const p = lay.stepPos.get(l.step_code)
    if (!p) continue
    const idx = byStep.get(l.step_code) ?? 0
    byStep.set(l.step_code, idx + 1)
    const off = lotOffset(idx, totals.get(l.step_code) ?? 1)
    const mesh = new THREE.Mesh(lotGeo, lotMat(l.priority))
    mesh.position.set(p.x + off.x, 0.95, p.z + off.z)
    mesh.userData = { baseY: 0.95, phase: Math.random() * Math.PI * 2, status: l.status }
    lotGroup.add(mesh)
  }

  ready.value = true
  frameCamera('overview', true)
}

/* ---------------- 相机 ---------------- */

function frameCamera(mode: 'overview' | 'top' | string, instant = false) {
  if (!camera || !controls || !layout.value) return
  const { bounds, center, zones } = layout.value
  const spanX = bounds.maxX - bounds.minX
  const spanZ = bounds.maxZ - bounds.minZ

  let pos: THREE.Vector3
  let target: THREE.Vector3

  if (mode === 'overview') {
    // 按视锥反算距离：横向用水平 FOV，纵向用"俯视投影后的进深"（乘 sin 俯角），
    // 取两者较大值，这样 3 行车间也能整块进画面，不会切掉最后一排。
    const vFov = THREE.MathUtils.degToRad(camera.fov)
    // 钳制宽高比：首帧容器宽度可能是中间态，极端 aspect 会把距离算到几千单位外，直接飞出雾区
    const aspect = Math.min(4, Math.max(0.45, camera.aspect || 1.6))
    const hFov = 2 * Math.atan(Math.tan(vFov / 2) * aspect)
    const pitch = 0.66
    const dW = spanX / 2 / Math.tan(hFov / 2)
    const dD = ((spanZ * Math.sin(pitch)) / 2) / Math.tan(vFov / 2)
    const dist = Math.max(dW, dD) * 1.24 + 10
    pos = new THREE.Vector3(
      center.x,
      dist * Math.sin(pitch),
      center.z + dist * Math.cos(pitch)
    )
    // 目标点略微下移：俯视时近处（+z）的内容投影会更靠下，抬高目标点会把整块画面压到底部
    target = new THREE.Vector3(center.x, -4, center.z)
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
  const hits = raycaster.intersectObjects(root.children, false)
  for (const h of hits) {
    const code = h.object.userData?.code
    if (h.object.userData?.kind === 'tool' && code) {
      return props.data.tools.find((t) => t.code === code) ?? null
    }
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

  // 停机机台闪烁
  const pulse = 0.35 + Math.abs(Math.sin(now * 2.4)) * 0.9
  for (const m of downTools) {
    const mat = m.material as THREE.MeshStandardMaterial
    mat.emissiveIntensity = pulse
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

  // 流动光点
  if (trafficCurve && flowDots.length) {
    for (const d of flowDots) {
      d.t = (d.t + dt * 0.03) % 1
      const p = trafficCurve.getPointAt(d.t)
      d.mesh.position.copy(p)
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
      flowDots.forEach((d) => (d.mesh.visible = false))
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

  scene.add(new THREE.HemisphereLight(0x9ec6ff, 0x0a1420, 1.15))
  const key = new THREE.DirectionalLight(0xffffff, 1.25)
  key.position.set(60, 120, 50)
  scene.add(key)
  const fill = new THREE.DirectionalLight(0x4f7fbf, 0.55)
  fill.position.set(-70, 60, -60)
  scene.add(fill)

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
  frameCamera('overview')
}
function toggleRotate() {
  autoRotate.value = !autoRotate.value
}

defineExpose({ focusZone, resetView, toggleRotate })
</script>

<template>
  <div class="twin" ref="host">
    <div class="twin-canvas" ref="canvasHost"></div>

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
      <button
        v-for="z in data?.zones.filter((v) => v.active)"
        :key="z.kind"
        @click="frameCamera(z.kind)"
      >
        {{ z.name }}
      </button>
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
        <div class="panel-code">{{ selected.code }}</div>
        <h3>{{ selected.name }}</h3>
        <div class="panel-tags">
          <span class="tag" :style="{ color: STATE_COLOR[selected.state], borderColor: STATE_COLOR[selected.state] }">
            {{ STATE_TEXT[selected.state] || selected.state }}
          </span>
          <span class="tag">{{ selected.vendor }}</span>
          <span class="tag">{{ selected.chambers }} 腔</span>
        </div>

        <div class="panel-block">
          <div class="panel-label">24h 利用率</div>
          <div class="util-bar">
            <i :style="{ width: selected.utilization + '%', background: selected.utilization > 80 ? '#22c55e' : selected.utilization > 55 ? '#38bdf8' : '#f59e0b' }"></i>
          </div>
          <div class="panel-num">{{ selected.utilization.toFixed(1) }}%</div>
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

        <p class="panel-note">
          机台状态与利用率取自 24 小时设备时间轴；在制批次按当前工步落位，位置只表达"在哪道工序"，不代表精确坐标。
        </p>
      </aside>
    </transition>

    <div class="twin-foot">
      <span>拖拽旋转 · 滚轮缩放 · 点击机台下钻</span>
      <span class="fps">{{ fps > 0 ? fps + " FPS" : "初始化中" }}</span>
    </div>

    <div v-if="!ready" class="twin-loading">场景构建中…</div>
  </div>
</template>
