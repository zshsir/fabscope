<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  api,
  type DefectEval,
  type Diagnosis,
  type Die,
  type Lot,
  type WaferDetail,
  type WaferItem,
} from '../api'

const FEATURE_LABEL: Record<string, string> = {
  fail_count: '失效 die 数',
  fail_ratio: '失效占比',
  inner_ratio: '内圈占比（面积 9.4%）',
  ring_ratio: '中环占比（面积 26.1%）',
  edge_ratio: '边缘占比（面积 41.9%）',
  linearity: '主成分占比',
  minor_std_mm: '次轴标准差 (mm)',
  local_share: '局部集中度',
}

const props = defineProps<{ route: string }>()

const lots = ref<Lot[]>([])
const lotNo = ref('')
const wafers = ref<WaferItem[]>([])
const activeId = ref<number | null>(null)
const detail = ref<WaferDetail | null>(null)
const diag = ref<Diagnosis | null>(null)
const evalInfo = ref<DefectEval | null>(null)
const loading = ref(false)

const tip = ref<{ show: boolean; x: number; y: number; text: string }>({
  show: false, x: 0, y: 0, text: '',
})

const goodRate = computed(() => detail.value?.yield_pct ?? 0)

function yieldClass(v: number) {
  if (v >= 97) return 'y-hi'
  if (v >= 94) return 'y-mid'
  return 'y-low'
}

async function loadLots() {
  const res = await api.wip({ route: props.route, limit: 40 })
  lots.value = res.items
  if (res.items.length) {
    lotNo.value = res.items[0].lot_no
  }
}

async function loadWafers() {
  if (!lotNo.value) return
  const res = await api.lotWafers(lotNo.value)
  wafers.value = res.items
  if (res.items.length) await loadWafer(res.items[0].id)
}

async function loadWafer(id: number) {
  loading.value = true
  activeId.value = id
  try {
    detail.value = await api.wafer(id)
    diag.value = await api.diagnose(id)
  } finally {
    loading.value = false
  }
}

function onDieEnter(e: MouseEvent, d: Die) {
  tip.value = {
    show: true,
    x: e.clientX,
    y: e.clientY,
    text: `X ${d.x.toFixed(1)} / Y ${d.y.toFixed(1)} mm · ${d.ok ? '良品' : '失效'}`,
  }
}
function onDieLeave() {
  tip.value.show = false
}

watch(lotNo, loadWafers)
watch(() => props.route, async () => {
  lotNo.value = ''
  wafers.value = []
  await loadLots()
  await loadWafers()
})
onMounted(async () => {
  await loadLots()

  // ?wafer=<id> 深链：直接定位到某一片，方便演示特定缺陷形态
  const wanted = Number(new URLSearchParams(location.search).get('wafer'))
  if (wanted) {
    const w = await api.wafer(wanted)
    // 深链指向的批次可能不在默认的 40 条里，先补进下拉框，否则选项显示为空
    if (!lots.value.some((l) => l.lot_no === w.lot_no)) {
      const res = await api.wip({ route: props.route, q: w.lot_no, limit: 1 })
      if (res.items.length) lots.value = [res.items[0], ...lots.value]
    }
    lotNo.value = w.lot_no
    await loadWafers()
    await loadWafer(wanted)
  } else {
    await loadWafers()
  }
  // 识别准确率在 800 片上离线验证，页面只取一次
  evalInfo.value = await api.defectEval(800)
})
</script>

<template>
  <div class="grid g-32">
    <!-- 左：批次与晶圆选择 -->
    <div class="card">
      <div class="card-head">
        <h2>晶圆良率分布</h2>
        <span class="hint" v-if="detail">
          {{ detail.lot_no }} · W#{{ detail.wafer_no }} · 缺陷形态：{{ detail.pattern_label }}
        </span>
      </div>

      <div style="display: flex; gap: 10px; align-items: center; margin-bottom: 12px">
        <div class="field" style="flex: 1">
          <select v-model="lotNo" style="width: 100%">
            <option v-for="l in lots" :key="l.lot_no" :value="l.lot_no">
              {{ l.lot_no }} · {{ l.step }} {{ l.step_name }}
            </option>
          </select>
        </div>
        <span class="pill normal">{{ wafers.length }} 片</span>
      </div>

      <div class="wafer-stage">
        <svg v-if="detail" class="wafer-svg" viewBox="-158 -158 316 316">
          <!-- 晶圆轮廓 -->
          <circle cx="0" cy="0" r="150" fill="#fbfdff" stroke="#cfdae8" stroke-width="1.6" />
          <circle cx="0" cy="0" r="146.5" fill="none" stroke="#eaf0f7" stroke-width="1" />
          <!-- 底部定位缺口 -->
          <path d="M -9 149.6 L 0 141 L 9 149.6 Z" fill="#ffffff" stroke="#cfdae8" stroke-width="1.4" stroke-linejoin="round" />

          <!-- die 阵列 -->
          <g shape-rendering="crispEdges">
            <rect
              v-for="(d, i) in detail.dies"
              :key="i"
              class="die"
              :x="d.x - 3.9"
              :y="d.y - 3.9"
              width="7.8"
              height="7.8"
              rx="0.9"
              :fill="d.ok ? '#b9cfe6' : '#d92b52'"
              @mouseenter="onDieEnter($event, d)"
              @mouseleave="onDieLeave"
            />
          </g>
        </svg>
      </div>

      <div style="display: flex; align-items: center; justify-content: center; gap: 18px; margin-top: 6px" class="legend">
        <span><i style="background: #c8d8ea"></i>良品 {{ detail?.die_good ?? 0 }}</span>
        <span><i style="background: #dc2b52"></i>失效 {{ detail?.die_fail ?? 0 }}</span>
        <span>总计 {{ detail?.die_total ?? 0 }} die</span>
      </div>
    </div>

    <!-- 右：指标与晶圆列表 -->
    <div class="grid" style="gap: 14px; align-content: start">
      <div class="card">
        <div class="card-head"><h2>单片良率</h2></div>
        <div style="display: flex; align-items: baseline; gap: 8px">
          <div class="kpi-value" :class="yieldClass(goodRate)" style="font-size: 34px">
            {{ goodRate.toFixed(2) }}<span class="kpi-unit">%</span>
          </div>
          <span class="pill" :class="detail?.pattern === 'none' ? 'running' : 'hold'">
            {{ detail?.pattern_label }}
          </span>
        </div>
        <div class="kv-list">
          <div class="kv-row"><span>良品 die</span><span>{{ detail?.die_good ?? '—' }}</span></div>
          <div class="kv-row"><span>失效 die</span><span>{{ detail?.die_fail ?? '—' }}</span></div>
          <div class="kv-row"><span>Die 尺寸</span><span>8 × 8 mm</span></div>
          <div class="kv-row"><span>晶圆规格</span><span>300 mm</span></div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h2>缺陷模式识别</h2>
          <span class="hint">空间特征规则分类</span>
          <div class="right">
            <span v-if="diag" class="pill" :class="diag.correct ? 'running' : 'hold'">
              {{ diag.correct ? '与标注一致' : '与标注不符' }}
            </span>
          </div>
        </div>

        <template v-if="diag">
          <div style="display: flex; align-items: baseline; gap: 8px">
            <div class="kpi-value" style="font-size: 22px">{{ diag.predicted_label }}</div>
            <span class="pill normal">置信度 {{ (diag.confidence * 100).toFixed(0) }}%</span>
          </div>

          <div class="kv-list">
            <div class="kv-row"><span>人工标注</span><span>{{ diag.actual_label }}</span></div>
            <div class="kv-row"><span>失效 die</span><span>{{ diag.features.fail_count }} / {{ detail?.die_total }}</span></div>
          </div>

          <div class="side-title" style="margin-top: 12px">判定依据</div>
          <div
            v-for="(r, i) in diag.reasons"
            :key="i"
            style="font-size: 12px; color: var(--ink2); line-height: 1.7; padding-left: 10px; position: relative"
          >
            <span style="position: absolute; left: 0; top: 7px; width: 3px; height: 3px; border-radius: 50%; background: #9aa6b8"></span>
            {{ r }}
          </div>

          <div class="side-title" style="margin-top: 12px">特征值</div>
          <div v-for="(v, k) in diag.features" :key="k" class="kv-row">
            <span>{{ FEATURE_LABEL[k] || k }}</span><span class="mono">{{ v }}</span>
          </div>

          <div v-if="evalInfo" style="margin-top: 12px; font-size: 11px; color: var(--ink3); line-height: 1.6">
            在 {{ evalInfo.total }} 片上离线验证：识别准确率
            <b style="color: var(--teal)">{{ (evalInfo.accuracy * 100).toFixed(1) }}%</b>
          </div>
        </template>
        <div v-else class="empty">选择晶圆后显示</div>
      </div>

      <div class="card">
        <div class="card-head">
          <h2>批次内晶圆</h2>
          <span class="hint">点击切换</span>
        </div>
        <div class="wafer-grid">
          <button
            v-for="w in wafers"
            :key="w.id"
            class="wafer-chip"
            :class="{ active: activeId === w.id }"
            @click="loadWafer(w.id)"
          >
            <div class="no">W{{ w.wafer_no }}</div>
            <div class="y" :class="yieldClass(w.yield_pct)">{{ w.yield_pct.toFixed(1) }}</div>
          </button>
        </div>
      </div>
    </div>

    <div v-if="tip.show" class="tooltip" :style="{ left: tip.x + 'px', top: tip.y + 'px' }">{{ tip.text }}</div>
  </div>
</template>
