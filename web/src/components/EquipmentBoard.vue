<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, type EquipmentData } from '../api'

const data = ref<EquipmentData | null>(null)
const group = ref('')

const GROUPS = [
  ['', '全部'],
  ['LITHO', '光刻'],
  ['ETCH', '刻蚀'],
  ['DEPO', '沉积'],
  ['IMPL', '注入'],
  ['CMP', '研磨'],
  ['CLEAN', '清洗'],
  ['METRO', '量测'],
]

const STATE_TEXT: Record<string, string> = {
  run: '加工', setup: '换型', idle: '空闲', pm: '保养', down: '停机',
}

const tools = computed(() =>
  (data.value?.tools ?? []).filter((t) => !group.value || t.group === group.value)
)

/** 时间轴刻度：按窗口起始时间每 4 小时一个点，用百分比定位与色块对齐。 */
const ticks = computed(() => {
  if (!data.value) return []
  const start = new Date(data.value.window.start)
  const hours = data.value.window.hours
  const out: { label: string; pct: number }[] = []
  for (let h = 0; h <= hours; h += 4) {
    const d = new Date(start.getTime() + h * 3600_000)
    out.push({ label: `${String(d.getHours()).padStart(2, '0')}:00`, pct: (h / hours) * 100 })
  }
  return out
})

async function load() {
  data.value = await api.equipment(24)
}

onMounted(load)

function blockStyle(b: { start: number; end: number }) {
  const hours = data.value?.window.hours ?? 24
  return {
    left: (b.start / hours) * 100 + '%',
    width: Math.max(((b.end - b.start) / hours) * 100, 0.25) + '%',
  }
}

function fmt(h: number) {
  if (!data.value) return ''
  const d = new Date(new Date(data.value.window.start).getTime() + h * 3600_000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
</script>

<template>
  <div class="grid" style="gap: 14px">
    <div class="grid g-3">
      <div class="card" style="padding: 13px 16px">
        <div class="kpi-label">平均利用率</div>
        <div class="kpi-value" style="font-size: 22px">{{ data?.summary.avg_utilization ?? '—' }}<span class="kpi-unit">%</span></div>
      </div>
      <div class="card" style="padding: 13px 16px">
        <div class="kpi-label">停机机台</div>
        <div class="kpi-value" style="font-size: 22px; color: var(--red)">
          {{ data?.summary.down ?? '—' }}<span class="kpi-unit">/ {{ data?.summary.total ?? '—' }} 台</span>
        </div>
      </div>
      <div class="card" style="padding: 13px 16px">
        <div class="kpi-label">统计窗口</div>
        <div class="kpi-value" style="font-size: 15px; font-weight: 600; padding-top: 4px">近 24 小时</div>
        <div class="kpi-foot" style="margin-top: 2px">{{ data?.window.start.slice(5, 16).replace('T', ' ') }} 起</div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>设备状态时间轴</h2>
        <span class="hint">按机台看换型、保养与停机占用</span>
        <div class="right">
          <div class="legend" style="margin-right: 8px">
            <span><i class="s-run" style="background: #3b6fd4"></i>加工</span>
            <span><i style="background: #a78bfa"></i>换型</span>
            <span><i style="background: #d5dde8"></i>空闲</span>
            <span><i style="background: #f0a93c"></i>保养</span>
            <span><i style="background: #d93a5c"></i>停机</span>
          </div>
          <div class="field">
            <select v-model="group">
              <option v-for="g in GROUPS" :key="g[0]" :value="g[0]">{{ g[1] }}</option>
            </select>
          </div>
          <button class="btn" @click="load">刷新</button>
        </div>
      </div>

      <div class="gantt">
        <div class="gantt-axis">
          <span
            v-for="(t, i) in ticks"
            :key="i"
            :style="{
              left: t.pct + '%',
              transform: i === 0 ? 'none' : i === ticks.length - 1 ? 'translateX(-100%)' : 'translateX(-50%)',
            }"
          >{{ t.label }}</span>
        </div>

        <div v-for="t in tools" :key="t.code" class="gantt-row">
          <div class="gantt-label">
            <span class="g">{{ t.group }}</span>
            <span :title="t.name" style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ t.code }}</span>
          </div>
          <div class="gantt-track">
            <div
              v-for="(b, i) in t.blocks"
              :key="i"
              class="gantt-block"
              :class="'s-' + b.state"
              :style="blockStyle(b)"
              :title="`${t.name}｜${STATE_TEXT[b.state] || b.state}｜${fmt(b.start)}–${fmt(b.end)}${b.lot ? '｜' + b.lot : ''}`"
            ></div>
          </div>
          <div class="gantt-util">{{ t.utilization.toFixed(1) }}%</div>
        </div>
      </div>
    </div>
  </div>
</template>
