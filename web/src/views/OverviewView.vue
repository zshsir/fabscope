<script setup lang="ts">
import { computed } from 'vue'
import type { Overview } from '../api'
import KpiCard from '../components/KpiCard.vue'
import YieldTrend from '../components/YieldTrend.vue'

const props = defineProps<{ data: Overview | null; route: string }>()

const STATE_COLOR: Record<string, string> = {
  run: '#3b6fd4', setup: '#a78bfa', idle: '#d5dde8', pm: '#f0a93c', down: '#d93a5c',
}
const STATE_TEXT: Record<string, string> = {
  run: '加工中', setup: '换型', idle: '空闲', pm: '保养', down: '停机',
}

const stateList = computed(() => {
  const s = props.data?.equipment_state ?? {}
  const total = Object.values(s).reduce((a, b) => a + b, 0) || 1
  return Object.entries(s)
    .filter(([, v]) => v > 0)
    .map(([k, v]) => ({ key: k, value: v, pct: (v / total) * 100, color: STATE_COLOR[k], text: STATE_TEXT[k] }))
})

/** 用 conic-gradient 画环形图，比引入图表库更轻。 */
const donutBg = computed(() => {
  let acc = 0
  const stops = stateList.value.map((s) => {
    const from = acc
    acc += s.pct
    return `${s.color} ${from.toFixed(1)}% ${acc.toFixed(1)}%`
  })
  return `conic-gradient(${stops.join(', ')})`
})

function ratioColor(r: number) {
  if (r >= 1) return '#dc3557'
  if (r >= 0.85) return '#e8a33d'
  return '#3b6fd4'
}
</script>

<template>
  <div class="grid" style="gap: 14px">
    <div class="grid g-6">
      <KpiCard label="在制品 WIP" :value="data?.kpi.wip_pcs ?? '—'" unit="片" :foot="`共 ${data?.kpi.lot_total ?? 0} 批在制`" />
      <KpiCard
        label="近 7 日良率"
        :value="data?.kpi.avg_yield ?? '—'"
        unit="%"
        :delta="data?.kpi.yield_delta"
        delta-label="环比上周"
      />
      <KpiCard label="设备综合利用率" :value="data?.kpi.utilization ?? '—'" unit="%" :foot="`停机 ${data?.kpi.down_tools ?? 0} 台`" />
      <KpiCard label="阻塞批次" :value="data?.kpi.hold_lots ?? '—'" unit="批" foot="缓存区满或待放行" />
      <KpiCard label="热批在制" :value="data?.kpi.hot_lots ?? '—'" unit="批" foot="需优先保障机台" />
      <KpiCard
        label="瓶颈工步"
        :value="data?.bottlenecks[0]?.code ?? '—'"
        :foot="data ? `${data.bottlenecks[0].name} 占用 ${(data.bottlenecks[0].ratio * 100).toFixed(0)}%` : ''"
      />
    </div>

    <div class="grid g-23">
      <YieldTrend :route="route" />

      <div class="card">
        <div class="card-head">
          <h2>设备状态分布</h2>
          <span class="hint">当前时刻</span>
        </div>
        <div style="display: flex; align-items: center; gap: 22px; padding: 6px 2px 0">
          <div style="position: relative; width: 116px; height: 116px; flex: 0 0 116px">
            <div :style="{ background: donutBg, width: '116px', height: '116px', borderRadius: '50%' }"></div>
            <div
              style="position: absolute; inset: 17px; background: #fff; border-radius: 50%; display: grid; place-items: center"
            >
              <div style="text-align: center; line-height: 1.2">
                <div style="font-size: 19px; font-weight: 700">{{ data?.equipment_state.run ?? 0 }}</div>
                <div style="font-size: 10px; color: var(--ink3)">加工中</div>
              </div>
            </div>
          </div>
          <div style="flex: 1">
            <div v-for="s in stateList" :key="s.key" style="display: flex; align-items: center; gap: 8px; padding: 4px 0; font-size: 11.5px">
              <i :style="{ width: '8px', height: '8px', borderRadius: '2px', background: s.color, display: 'inline-block' }"></i>
              <span style="color: var(--ink2)">{{ s.text }}</span>
              <span style="margin-left: auto; color: var(--ink3)" class="mono">{{ s.value }} 台</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="grid g-2">
      <div class="card">
        <div class="card-head">
          <h2>瓶颈工序 Top 5</h2>
          <span class="hint">按缓存区占用率</span>
        </div>
        <div v-for="b in data?.bottlenecks ?? []" :key="b.code" class="bottleneck-row">
          <span class="nm">{{ b.code }} {{ b.name }}</span>
          <div class="track">
            <i :style="{ width: Math.min(100, b.ratio * 100) + '%', background: ratioColor(b.ratio) }"></i>
          </div>
          <span class="pct" :style="{ color: ratioColor(b.ratio) }">{{ (b.ratio * 100).toFixed(0) }}%</span>
        </div>
        <p style="font-size: 11px; color: var(--ink3); margin-top: 10px; line-height: 1.6">
          占用率 = 该工步在制片数 / 缓存区容量，超过 100% 表示已阻塞，需要调整派工或加开设备。
        </p>
      </div>

      <div class="card">
        <div class="card-head">
          <h2>异常与提醒</h2>
          <span class="hint">按影响面排序</span>
        </div>
        <div v-for="(a, i) in data?.alerts ?? []" :key="i" class="alert-item">
          <span class="lv" :class="a.level"></span>
          <span>{{ a.text }}</span>
        </div>
      </div>
    </div>
  </div>
</template>
