<script setup lang="ts">
/**
 * 周报 / 月报。
 *
 * 取舍：
 * - 报告本身由后端算（口径和大屏同源），前端只管"怎么读"。所以这一屏的重点是
 *   信息层级：一眼看到哪几个维度出问题，再往下看具体指标和一句话结论。
 * - 标记不是装饰。每个数字带 grade，配一句"为什么是这个颜色"的建议，
 *   否则红色只让人焦虑，不产生动作。
 * - 导出走服务端：页面上看到的和导出的必须是同一份数据，否则用户会发现对不上。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { api, type Grade, type ReportData, type ReportDimension } from '../api'

const props = defineProps<{ route: string }>()

const period = ref<'week' | 'month'>('week')
const data = ref<ReportData | null>(null)
const loading = ref(false)
const error = ref('')
const activeDim = ref('')

const GRADE_TEXT: Record<Grade, string> = { good: '达标', warn: '关注', bad: '异常', info: '参考' }
const empty = computed(() => !loading.value && !data.value)

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await api.report(period.value, props.route)
    if (!activeDim.value && data.value) activeDim.value = data.value.dimensions[0]?.key ?? ''
  } catch (e) {
    error.value = String(e)
  } finally {
    loading.value = false
  }
}

onMounted(load)
watch(() => [props.route, period.value], load)

const dim = computed<ReportDimension | null>(() => {
  const d = data.value
  if (!d) return null
  return d.dimensions.find((x) => x.key === activeDim.value) ?? d.dimensions[0] ?? null
})

const badCount = computed(() => data.value?.dimensions.filter((d) => d.grade === 'bad').length ?? 0)
const warnCount = computed(() => data.value?.dimensions.filter((d) => d.grade === 'warn').length ?? 0)

function download(fmt: 'md' | 'xlsx') {
  const url = api.reportExportUrl(period.value, props.route, fmt)
  const a = document.createElement('a')
  a.href = url
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
}

function deltaText(d: number | null): string {
  if (d === null || d === undefined) return ''
  return `${d > 0 ? '+' : ''}${d.toFixed(2)}`
}
</script>

<template>
  <div class="report">
    <div class="rp-bar">
      <div class="rp-seg">
        <button :class="{ on: period === 'week' }" @click="period = 'week'">周报</button>
        <button :class="{ on: period === 'month' }" @click="period = 'month'">月报</button>
      </div>
      <div class="rp-meta" v-if="data">
        {{ data.window.start }} ~ {{ data.window.end }} · {{ data.window.days }} 天 · 生成于 {{ data.generated_at.replace('T', ' ') }}
      </div>
      <div class="rp-spacer"></div>
      <button class="btn" @click="load" :disabled="loading">{{ loading ? '生成中…' : '重新生成' }}</button>
      <button class="btn" @click="download('md')">导出 Markdown</button>
      <button class="btn primary" @click="download('xlsx')">导出 Excel</button>
    </div>

    <div v-if="error" class="rp-err">{{ error }}</div>
    <div v-if="empty && !error" class="rp-empty">选择周期后自动生成</div>

    <template v-if="data">
      <div class="rp-hero" :class="data.overall">
        <div class="rp-hero-l">
          <div class="rp-hero-t">{{ data.title }} · {{ data.route }}</div>
          <div class="rp-hero-s">{{ data.summary }}</div>
          <div class="rp-hero-tags">
            <span class="rp-tag bad" v-if="badCount">{{ badCount }} 项异常</span>
            <span class="rp-tag warn" v-if="warnCount">{{ warnCount }} 项关注</span>
            <span class="rp-tag good" v-if="!badCount && !warnCount">全维度达标</span>
          </div>
        </div>
        <div class="rp-hero-r">
          <div class="rp-verdict" :class="data.overall">{{ data.overall_cn }}</div>
          <div class="rp-verdict-sub">综合评级</div>
        </div>
      </div>

      <!-- 维度带：五个维度横向铺开，颜色一眼看出哪块出问题 -->
      <div class="rp-dims">
        <button
          v-for="d in data.dimensions"
          :key="d.key"
          class="rp-dim"
          :class="[d.grade, { on: dim?.key === d.key }]"
          @click="activeDim = d.key"
        >
          <div class="rp-dim-top">
            <span class="rp-dim-name">{{ d.name }}</span>
            <span class="rp-dot"></span>
          </div>
          <div class="rp-dim-head">{{ d.headline }}</div>
          <div class="rp-dim-grade">{{ d.grade_cn }}</div>
        </button>
      </div>

      <div class="rp-cols" v-if="dim">
        <div class="rp-card">
          <div class="rp-card-h">
            <b>{{ dim.name }}</b>
            <span class="rp-badge" :class="dim.grade">{{ GRADE_TEXT[dim.grade] }}</span>
          </div>
          <div class="rp-metrics">
            <div v-for="m in dim.metrics" :key="m.label" class="rp-metric" :class="m.grade">
              <div class="rp-m-label">{{ m.label }}</div>
              <div class="rp-m-val">
                {{ m.value }}<i v-if="m.unit">{{ m.unit }}</i>
              </div>
              <div class="rp-m-foot">
                <span v-if="m.delta !== null && m.delta !== undefined" class="rp-m-delta" :class="m.delta >= 0 ? 'up' : 'down'">
                  {{ deltaText(m.delta) }}
                </span>
                <span class="rp-m-note">{{ m.note }}</span>
              </div>
            </div>
          </div>
        </div>

        <div class="rp-card">
          <div class="rp-card-h"><b>本周解读</b><span class="rp-hint">按标记给出可执行动作</span></div>
          <ul class="rp-findings">
            <li v-for="(f, i) in dim.findings" :key="i">
              <span class="rp-fdot" :class="dim.grade"></span>{{ f }}
            </li>
          </ul>
        </div>
      </div>

      <div class="rp-card rp-thresh">
        <div class="rp-card-h"><b>标记规则</b><span class="rp-hint">红黄绿阈值，可核对</span></div>
        <div class="rp-thr-row">
          <span>良率相对目标</span>
          <span class="rp-thr good">≥ +{{ data.thresholds.yield_gap.good }}pt</span>
          <span class="rp-thr warn">≥ {{ data.thresholds.yield_gap.warn }}pt</span>
          <span class="rp-thr bad">低于</span>
        </div>
        <div class="rp-thr-row">
          <span>设备稼动率</span>
          <span class="rp-thr good">≥ {{ data.thresholds.utilization.good }}%</span>
          <span class="rp-thr warn">≥ {{ data.thresholds.utilization.warn }}%</span>
          <span class="rp-thr bad">低于</span>
        </div>
        <div class="rp-thr-row">
          <span>报废率</span>
          <span class="rp-thr good">≤ {{ data.thresholds.scrap.good }}%</span>
          <span class="rp-thr warn">≤ {{ data.thresholds.scrap.warn }}%</span>
          <span class="rp-thr bad">高于</span>
        </div>
        <div class="rp-thr-row">
          <span>工步容量占用</span>
          <span class="rp-thr good">≤ {{ Math.round(data.thresholds.step_ratio.good * 100) }}%</span>
          <span class="rp-thr warn">≤ {{ Math.round(data.thresholds.step_ratio.warn * 100) }}%</span>
          <span class="rp-thr bad">超过</span>
        </div>
        <div class="rp-thr-row">
          <span>超期批次</span>
          <span class="rp-thr good">≤ {{ data.thresholds.overdue.good }}</span>
          <span class="rp-thr warn">≤ {{ data.thresholds.overdue.warn }}</span>
          <span class="rp-thr bad">更多</span>
        </div>
      </div>
    </template>
  </div>
</template>
