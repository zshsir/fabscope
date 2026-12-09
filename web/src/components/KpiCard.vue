<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  label: string
  value: string | number
  unit?: string
  delta?: number
  deltaLabel?: string
  foot?: string
  spark?: number[]
}>()

const deltaClass = computed(() => ((props.delta ?? 0) >= 0 ? 'up' : 'down'))

/** 迷你趋势线：把一组数值映射成 64×22 的折线，不引图表库。 */
const sparkPath = computed(() => {
  const d = props.spark
  if (!d || d.length < 2) return ''
  const w = 64, h = 22
  const min = Math.min(...d), max = Math.max(...d)
  const span = max - min || 1
  return d
    .map((v, i) => {
      const x = (i / (d.length - 1)) * w
      const y = h - ((v - min) / span) * h
      return `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
})
</script>

<template>
  <div class="kpi">
    <div class="kpi-label">{{ label }}</div>
    <div class="kpi-value">
      {{ value }}<span v-if="unit" class="kpi-unit">{{ unit }}</span>
    </div>
    <div class="kpi-foot">
      <template v-if="delta !== undefined">
        <span class="delta" :class="deltaClass">{{ delta >= 0 ? '▲' : '▼' }} {{ Math.abs(delta) }}</span>
        <span>{{ deltaLabel || '环比' }}</span>
      </template>
      <span v-else-if="foot">{{ foot }}</span>
    </div>
    <svg v-if="sparkPath" class="spark" width="64" height="22" viewBox="0 0 64 22">
      <path :d="sparkPath" fill="none" stroke="#9db4d4" stroke-width="1.4" stroke-linejoin="round" />
    </svg>
  </div>
</template>
