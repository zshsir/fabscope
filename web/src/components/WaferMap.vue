<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api, type Die, type Lot, type WaferDetail, type WaferItem } from '../api'

const props = defineProps<{ route: string }>()

const lots = ref<Lot[]>([])
const lotNo = ref('')
const wafers = ref<WaferItem[]>([])
const activeId = ref<number | null>(null)
const detail = ref<WaferDetail | null>(null)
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
  await loadWafers()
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
