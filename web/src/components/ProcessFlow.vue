<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Graph } from '@antv/x6'
import type { FlowNode, ProcessFlow } from '../api'
import { registerFabShapes } from '../graph/fab-shapes'

/**
 * 纯展示组件：只负责把传入的流程数据画出来，不发请求。
 * 数据加载与刷新统一由 App 管理，避免每个视图各拉一份导致口径不一致。
 *
 * 画布生命周期上有两个坑，这里都做了处理：
 * 1. 不用 autoResize —— 它和 zoom 变换叠加时会在某些容器下反复触发尺寸重算，
 *    表现为来回切换 tab 后画布越变越大。改成 ResizeObserver 显式 resize，只跟随容器尺寸。
 * 2. 容器可能被复用（切换 tab 重建组件），初始化前清一次 innerHTML，
 *    卸载时 dispose 后再清一次，保证不会残留多个 .x6-graph 节点。
 */
const props = defineProps<{ data: ProcessFlow | null; loading?: boolean }>()
const emit = defineEmits<{ (e: 'select', node: FlowNode): void }>()

const container = ref<HTMLDivElement>()
let graph: Graph | null = null
let observer: ResizeObserver | null = null

/** 按容器实际尺寸等比缩放并居中，代替 zoomToFit 的自动行为。 */
function fit() {
  const el = container.value
  if (!graph || !el || !props.data) return
  const w = el.clientWidth
  const h = el.clientHeight
  if (!w || !h) return
  const scale = Math.min(1, w / (props.data.canvas.width + 72), h / (props.data.canvas.height + 104))
  graph.zoomTo(scale)
  graph.centerContent()
}

function draw() {
  if (!graph) return
  graph.clearCells()
  const d = props.data
  if (!d) return

  const byId = new Map(d.nodes.map((n) => [n.id, n]))

  for (const n of d.nodes) {
    graph.addNode({
      id: n.id,
      shape: `fab-${n.status}`,
      x: n.x,
      y: n.y,
      width: n.w,
      height: n.h,
      data: n,
    })
  }

  const bottomY = Math.max(...d.nodes.map((n) => n.y + n.h)) + 34

  for (const e of d.edges) {
    const a = byId.get(e.source)
    const b = byId.get(e.target)
    if (!a || !b) continue
    const rework = e.kind === 'rework'
    const sameRow = Math.abs(a.y - b.y) < 1

    // 蛇形布局下锚点要跟着走向变：同一行按左右关系取边，
    // 跨行则从底部出、顶部进，否则正交路由会绕出很长的回头线。
    let sourceAnchor = 'bottom'
    let targetAnchor = 'top'
    if (sameRow) {
      sourceAnchor = b.x > a.x ? 'right' : 'left'
      targetAnchor = b.x > a.x ? 'left' : 'right'
    }

    // 返工边不参与蛇形走向，单独沿左侧外沿绕一圈，避免穿过中间工步
    const vertices = rework
      ? [
          { x: a.x + a.w / 2, y: bottomY },
          { x: -44, y: bottomY },
          { x: -44, y: b.y + b.h / 2 },
        ]
      : undefined

    graph.addEdge({
      source: { cell: e.source, anchor: { name: rework ? 'bottom' : sourceAnchor } },
      target: { cell: e.target, anchor: { name: rework ? 'left' : targetAnchor } },
      vertices,
      router: { name: 'orth' },
      connector: { name: 'rounded', args: { radius: 10 } },
      zIndex: 0,
      attrs: {
        line: {
          stroke: rework ? '#e0a13c' : '#c3d0e0',
          strokeWidth: rework ? 1.5 : 1.6,
          strokeDasharray: rework ? '6 4' : undefined,
          targetMarker: { name: 'block', width: 7, height: 5 },
        },
      },
    })
  }

  nextTick(fit)
}

onMounted(() => {
  const el = container.value!
  el.innerHTML = ''
  registerFabShapes()

  graph = new Graph({
    container: el,
    width: el.clientWidth || 900,
    height: el.clientHeight || 420,
    background: { color: 'transparent' },
    grid: { visible: true, size: 8, type: 'dot', args: { color: '#e3e9f2' } },
    panning: { enabled: true },
    mousewheel: { enabled: true, modifiers: ['ctrl', 'meta'], minScale: 0.5, maxScale: 1.6 },
    interacting: {
      nodeMovable: false,
      edgeMovable: false,
      vertexMovable: false,
      arrowheadMovable: false,
    },
  })

  graph.on('node:click', ({ node }) => {
    const n = node.getData() as FlowNode
    el.querySelectorAll<HTMLElement>('.fab-node').forEach((item) => {
      item.classList.toggle('selected', item.dataset.id === n.id)
    })
    emit('select', n)
  })

  // 只跟随容器尺寸变化，不参与缩放，避免和 fit() 互相触发
  observer = new ResizeObserver(() => {
    if (!graph) return
    const w = el.clientWidth
    const h = el.clientHeight
    if (w > 0 && h > 0) graph.resize(w, h)
  })
  observer.observe(el)

  draw()
})

watch(() => props.data, draw, { deep: false })

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
  graph?.dispose()
  graph = null
  // 双保险：dispose 之后再清一次，避免切回该 tab 时出现叠加的画布
  if (container.value) container.value.innerHTML = ''
})
</script>

<template>
  <div class="card" style="padding-bottom: 10px">
    <div class="card-head">
      <h2>工序流程图</h2>
      <span class="hint" v-if="data">
        {{ data.route.name }} · {{ data.route.product }} · 共 {{ data.route.step_total }} 道工步
      </span>
      <div class="right">
        <div class="legend">
          <span><i style="background: #fff; border: 1px solid #d8e0ea"></i>正常</span>
          <span><i style="background: #f0c48a"></i>接近满载</span>
          <span><i style="background: #e79aa9"></i>缓存区满</span>
          <span><i style="background: #e0a13c"></i>返工回流</span>
        </div>
      </div>
    </div>
    <div
      ref="container"
      class="flow-canvas"
      :style="{ height: ((data?.canvas.height ?? 380) + 104) + 'px' }"
    ></div>
  </div>
</template>
