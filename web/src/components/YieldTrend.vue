<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { api, type YieldTrendData } from '../api'

echarts.use([LineChart, GridComponent, TooltipComponent, MarkLineComponent, CanvasRenderer])

const props = defineProps<{ route: string }>()
const el = ref<HTMLDivElement>()
const data = ref<YieldTrendData | null>(null)
let chart: echarts.ECharts | null = null

function draw() {
  if (!el.value || !data.value) return
  if (!chart) chart = echarts.init(el.value)
  const d = data.value
  const days = d.points.map((p) => p.day.slice(5))
  const values = d.points.map((p) => p.yield)

  chart.setOption({
    animationDuration: 420,
    grid: { left: 46, right: 54, top: 20, bottom: 28 },
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#0f172a',
      borderWidth: 0,
      textStyle: { color: '#fff', fontSize: 11 },
      formatter: (ps: any[]) => {
        const p = ps[0]
        const pt = d.points[p.dataIndex]
        return `${pt.day}<br/>良率 <b>${pt.yield}%</b><br/>投片 ${pt.wafers} 片`
      },
    },
    xAxis: {
      type: 'category',
      data: days,
      boundaryGap: false,
      axisLine: { lineStyle: { color: '#e4eaf2' } },
      axisTick: { show: false },
      axisLabel: { color: '#8d99ac', fontSize: 10, interval: Math.max(0, Math.floor(days.length / 8)) },
    },
    yAxis: {
      type: 'value',
      min: (v: any) => Math.floor(v.min - 0.6),
      max: (v: any) => Math.ceil(v.max + 0.6),
      splitLine: { lineStyle: { color: '#eef2f7' } },
      axisLabel: { color: '#8d99ac', fontSize: 10, formatter: '{value}%' },
    },
    series: [
      {
        type: 'line',
        smooth: true,
        symbol: 'none',
        data: values,
        lineStyle: { width: 2, color: '#1a56db' },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(26,86,219,0.18)' },
            { offset: 1, color: 'rgba(26,86,219,0.01)' },
          ]),
        },
        markLine: {
          silent: true,
          symbol: 'none',
          data: [
            {
              yAxis: d.target,
              lineStyle: { color: '#e0a13c', type: 'dashed', width: 1.2 },
              label: { formatter: `目标 ${d.target}%`, position: 'end', color: '#b45309', fontSize: 10 },
            },
            {
              yAxis: d.spc.ucl,
              lineStyle: { color: '#cbd5e1', type: 'dotted', width: 1 },
              label: { formatter: `UCL ${d.spc.ucl}`, position: 'insideEndTop', color: '#94a3b8', fontSize: 9 },
            },
            {
              yAxis: d.spc.lcl,
              lineStyle: { color: '#cbd5e1', type: 'dotted', width: 1 },
              label: { formatter: `LCL ${d.spc.lcl}`, position: 'insideEndBottom', color: '#94a3b8', fontSize: 9 },
            },
          ],
        },
      },
    ],
  })
}

async function load() {
  data.value = await api.trend(props.route, 60)
  draw()
}

const onResize = () => chart?.resize()

onMounted(async () => {
  await load()
  window.addEventListener('resize', onResize)
})
watch(() => props.route, load)
onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div class="card">
    <div class="card-head">
      <h2>良率趋势与 SPC 控制图</h2>
      <span class="hint">近 60 天 · 3σ 控制限</span>
      <div class="right">
        <span class="pill normal">均值 {{ data?.spc.mean ?? '—' }}%</span>
        <span class="pill normal">σ {{ data?.spc.sigma ?? '—' }}</span>
      </div>
    </div>
    <div ref="el" style="height: 236px"></div>
  </div>
</template>
