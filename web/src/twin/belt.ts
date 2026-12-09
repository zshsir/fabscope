/**
 * 传送带：把"工艺在流动"这件事画成东西。
 *
 * 为什么不是一条虚线：虚线只能说明"这两点之间有连接"，说不出方向和动感。
 * 真实产线里物料是**在带上走**的，所以这里生成一条真正的带子——
 * 带面（滚花贴图沿 UV 滚动）+ 两侧护栏 + 支腿 + 定期滚筒，肉眼看到的就是带子在跑。
 *
 * 几何做法：沿中心线等距采样，每个采样点算切向 → 法向，向两侧扩出带面顶点，
 * 拼成一条带状 BufferGeometry。比逐个摆方块省一个数量级的面数，转弯处还是连续的。
 */
import * as THREE from 'three'
import type { BeltPoint } from './layout'
import { BELT_Y, BELT_W } from './layout'

export interface BeltHandle {
  group: THREE.Group
  curve: THREE.CatmullRomCurve3
  /** 每帧调用：滚贴图 + 转滚筒，让带子看起来在动 */
  tick: (now: number, dt: number) => void
}

type Track = <T extends THREE.BufferGeometry | THREE.Material>(x: T) => T

/** 带面贴图：深色底 + 分节细线 + 中央导向亮条 + 一道斜向高光。
 *  斜光是最关键的——滚动时它就是"这道光在往前走"，纯色永远看不出来。 */
function beltTexture(): THREE.CanvasTexture {
  const S = 128
  const cv = document.createElement('canvas')
  cv.width = S
  cv.height = S
  const g = cv.getContext('2d')!
  g.fillStyle = '#0e1d2b'
  g.fillRect(0, 0, S, S)

  g.strokeStyle = '#1b3550'
  g.lineWidth = 2
  for (let x = 0; x < S; x += 28) {
    g.beginPath()
    g.moveTo(x + 0.5, 0)
    g.lineTo(x + 0.5, S)
    g.stroke()
  }

  const grad = g.createLinearGradient(0, 0, S, 0)
  grad.addColorStop(0, 'rgba(56,189,248,0)')
  grad.addColorStop(0.5, 'rgba(56,189,248,0.55)')
  grad.addColorStop(1, 'rgba(56,189,248,0)')
  g.fillStyle = grad
  g.fillRect(0, S * 0.42, S, S * 0.16)

  g.strokeStyle = 'rgba(148,233,255,0.20)'
  g.lineWidth = 5
  g.beginPath()
  g.moveTo(0, S)
  g.lineTo(S, 0)
  g.stroke()

  const tex = new THREE.CanvasTexture(cv)
  tex.wrapS = THREE.RepeatWrapping
  tex.wrapT = THREE.ClampToEdgeWrapping
  tex.anisotropy = 4
  return tex
}

export function buildBelt(lay: { belt: BeltPoint[] }, track: Track): BeltHandle | null {
  const pts = lay.belt
  if (pts.length < 2) return null

  const group = new THREE.Group()
  const curve = new THREE.CatmullRomCurve3(
    pts.map((p) => new THREE.Vector3(p.x, BELT_Y, p.z)),
    false,
    'centripetal',
    0.4
  )
  const len = curve.getLength()
  const N = Math.max(80, Math.round(len / 0.8))
  const span = curve.getSpacedPoints(N)

  const up = new THREE.Vector3(0, 1, 0)
  const tan = new THREE.Vector3()
  const nrm = new THREE.Vector3()
  const half = BELT_W / 2

  /* 采样点 + 切向/法向，后面护栏、支腿、滚筒都要用，一次算好 */
  const frames = span.map((p, i) => {
    curve.getTangentAt(Math.min(1, i / N), tan)
    nrm.crossVectors(tan, up).normalize()
    return { p, t: tan.clone(), n: nrm.clone() }
  })

  /* 带面 */
  const pos: number[] = []
  const uv: number[] = []
  const idx: number[] = []
  let run = 0
  for (let i = 0; i < frames.length; i++) {
    const { p, n } = frames[i]
    if (i > 0) run += p.distanceTo(frames[i - 1].p)
    pos.push(p.x - n.x * half, p.y, p.z - n.z * half)
    pos.push(p.x + n.x * half, p.y, p.z + n.z * half)
    uv.push(run / 6, 0, run / 6, 1)
    if (i < frames.length - 1) {
      const a = i * 2
      idx.push(a, a + 2, a + 1, a + 1, a + 2, a + 3)
    }
  }
  const geo = track(new THREE.BufferGeometry())
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2))
  geo.setIndex(idx)
  geo.computeVertexNormals()

  const tex = track(beltTexture())
  const beltMat = track(
    new THREE.MeshStandardMaterial({
      map: tex,
      emissiveMap: tex,
      emissive: 0x8fd3ef,
      emissiveIntensity: 0.34,
      roughness: 0.6,
      metalness: 0.25,
      side: THREE.DoubleSide,
    })
  )
  group.add(new THREE.Mesh(geo, beltMat))

  /* 护栏：两条沿带子走的圆管。有了护栏才像传送带，不然是块发光地毯 */
  const railMat = track(new THREE.MeshStandardMaterial({ color: '#7f97ae', roughness: 0.38, metalness: 0.9 }))
  for (const o of [-1, 1]) {
    const railPts = frames.map((f) => new THREE.Vector3(f.p.x + f.n.x * half * o, BELT_Y + 0.14, f.p.z + f.n.z * half * o))
    const rg = track(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(railPts), railPts.length, 0.042, 5, false))
    group.add(new THREE.Mesh(rg, railMat))
  }

  /* 支腿：每 9 米一对，把带子架离地面 */
  const legGeo = track(new THREE.BoxGeometry(0.11, BELT_Y, 0.11))
  const legMat = track(new THREE.MeshStandardMaterial({ color: '#2a3a4c', roughness: 0.6, metalness: 0.7 }))
  let acc = 0
  for (let i = 1; i < frames.length; i++) {
    acc += frames[i].p.distanceTo(frames[i - 1].p)
    if (acc < 9) continue
    acc = 0
    const { p, n } = frames[i]
    for (const o of [-1, 1]) {
      const leg = new THREE.Mesh(legGeo, legMat)
      leg.position.set(p.x + n.x * half * o * 0.84, BELT_Y / 2, p.z + n.z * half * o * 0.84)
      group.add(leg)
    }
  }

  /* 滚筒：横向圆棒。轴 = 带面法向，绕自身轴转就是"滚" */
  const rollerGeo = track(new THREE.CylinderGeometry(0.085, 0.085, BELT_W * 0.94, 8))
  const rollerMat = track(new THREE.MeshStandardMaterial({ color: '#c7d8e8', roughness: 0.28, metalness: 0.95 }))
  const rollers: THREE.Mesh[] = []
  let racc = 0
  for (let i = 1; i < frames.length; i++) {
    racc += frames[i].p.distanceTo(frames[i - 1].p)
    if (racc < 5) continue
    racc = 0
    const { p, n } = frames[i]
    const m = new THREE.Mesh(rollerGeo, rollerMat)
    m.position.set(p.x, BELT_Y + 0.03, p.z)
    // 圆柱默认轴是 +Y，转到带面法向上
    m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), n)
    group.add(m)
    rollers.push(m)
  }

  let offset = 0
  return {
    group,
    curve,
    tick: (_now: number, dt: number) => {
      offset = (offset + dt * 0.42) % 1
      tex.offset.x = -offset
      for (const r of rollers) r.rotateY(dt * 3.2)
    },
  }
}
