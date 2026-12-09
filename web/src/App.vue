<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, type FlowNode, type Overview, type ProcessFlow, type TwinData } from './api'
import OverviewView from './views/OverviewView.vue'
import ProcessFlowChart from './components/ProcessFlow.vue'
import WipBoard from './components/WipBoard.vue'
import WaferMap from './components/WaferMap.vue'
import EquipmentBoard from './components/EquipmentBoard.vue'
// three.js 有 136KB(gzip)，绝大多数时间用户不看这一屏，所以按需加载：
// 首屏不必为它付代价，点进「数字孪生」时再拉这个 chunk。
const TwinView = defineAsyncComponent(() => import('./components/TwinView.vue'))

type Tab = 'overview' | 'twin' | 'flow' | 'wip' | 'wafer' | 'equipment'

const TABS: { key: Tab; label: string; sub: string }[] = [
  { key: 'overview', label: '总览', sub: '产线健康度与关键指标' },
  { key: 'twin', label: '数字孪生', sub: '车间三维实时态势' },
  { key: 'flow', label: '工序流程', sub: '工艺路线与在制分布' },
  { key: 'wip', label: '在制品', sub: '批次级在制明细' },
  { key: 'wafer', label: '晶圆良率', sub: 'Die 级良率分布与缺陷形态' },
  { key: 'equipment', label: '设备状态', sub: '机台时间轴与利用率' },
]

// 默认落在数字孪生：这一屏最能说明"这是条真实产线"，也是简历/演示的第一印象。
// 想看指标可以点左侧「总览」，深链 ?tab=overview 仍然生效。
const tab = ref<Tab>('twin')
const route = ref('RT-28LP')

// 支持 ?tab=flow&route=RT-40HV 深链：便于直接分享某一页，
// 也让自动化截图能定位到具体视图与具体工艺路线
const params = new URLSearchParams(location.search)
const initialTab = params.get('tab')
if (initialTab && TABS.some((t) => t.key === initialTab)) tab.value = initialTab as Tab
const initialRoute = params.get('route')
if (initialRoute && ['RT-28LP', 'RT-40HV'].includes(initialRoute)) route.value = initialRoute

function setTab(k: Tab) {
  tab.value = k
  const url = new URL(location.href)
  url.searchParams.set('tab', k)
  history.replaceState(null, '', url.toString())
}
const overview = ref<Overview | null>(null)
const twin = ref<TwinData | null>(null)
const flow = ref<ProcessFlow | null>(null)
const loading = ref(false)
const selected = ref<FlowNode | null>(null)
const clock = ref('')

let timer: number | undefined

const currentTab = computed(() => TABS.find((t) => t.key === tab.value)!)
const steps = computed(() =>
  (flow.value?.nodes ?? []).map((n) => ({ code: n.id, name: n.name }))
)

function tick() {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  clock.value = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

async function refresh() {
  loading.value = true
  try {
    const [o, f, t] = await Promise.all([
      api.overview(),
      api.processFlow(route.value),
      api.twin(route.value),
    ])
    overview.value = o
    flow.value = f
    twin.value = t
  } catch (e) {
    console.error(e)
  } finally {
    loading.value = false
  }
}

function switchRoute(r: string) {
  if (route.value === r) return
  route.value = r
  const url = new URL(location.href)
  url.searchParams.set('route', r)
  history.replaceState(null, '', url.toString())
  refresh()
}

onMounted(() => {
  tick()
  timer = window.setInterval(tick, 30_000)
  refresh()
})

onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <div class="app">
    <aside class="rail">
      <div class="brand">
        <div class="brand-mark">
          <svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="1.8">
            <circle cx="12" cy="12" r="9" />
            <circle cx="12" cy="12" r="3.4" />
            <path d="M12 3v5.6M12 15.4V21M3 12h5.6M15.4 12H21" stroke-linecap="round" />
          </svg>
        </div>
        <div>
          <div class="brand-name">FabScope</div>
          <div class="brand-sub">晶圆智造可视化平台</div>
        </div>
      </div>

      <nav class="nav">
        <button
          v-for="t in TABS"
          :key="t.key"
          class="nav-item"
          :class="{ active: tab === t.key }"
          @click="setTab(t.key)"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">
            <template v-if="t.key === 'overview'">
              <rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" />
              <rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" />
            </template>
            <template v-else-if="t.key === 'twin'">
              <path d="M12 2.8 20.5 7v10L12 21.2 3.5 17V7L12 2.8Z" stroke-linejoin="round" />
              <path d="M3.5 7 12 11.4 20.5 7M12 11.4v9.8" stroke-linejoin="round" />
            </template>
            <template v-else-if="t.key === 'flow'">
              <circle cx="6" cy="6" r="2.4" /><circle cx="18" cy="12" r="2.4" /><circle cx="6" cy="18" r="2.4" />
              <path d="M8.4 6h4.2a3 3 0 0 1 3 3v.6M8.4 18h4.2a3 3 0 0 0 3-3v-.6" stroke-linecap="round" />
            </template>
            <template v-else-if="t.key === 'wip'">
              <path d="M12 3 3 7.5 12 12l9-4.5L12 3Z" stroke-linejoin="round" />
              <path d="M3 12.5 12 17l9-4.5M3 17 12 21.5 21 17" stroke-linejoin="round" />
            </template>
            <template v-else-if="t.key === 'wafer'">
              <circle cx="12" cy="12" r="8.4" /><path d="M7.5 16.5 16.5 7.5" stroke-linecap="round" />
              <path d="M9 13.2v1.2M11.4 10.8v1.2M13.8 8.4v1.2" stroke-linecap="round" />
            </template>
            <template v-else>
              <path d="M3 12h3.6l2.4-6 3.6 12 2.4-6H21" stroke-linecap="round" stroke-linejoin="round" />
            </template>
          </svg>
          {{ t.label }}
          <span v-if="t.key === 'wip' && overview?.kpi.hold_lots" class="nav-badge">{{ overview.kpi.hold_lots }}</span>
        </button>
      </nav>

      <div class="rail-foot">
        <div><b>数据口径</b></div>
        <div>在制 = 未完工批次片数</div>
        <div>良率 = 良品 die / 总 die</div>
        <div style="margin-top: 8px; opacity: .7">v1.0 · Demo 数据</div>
      </div>
    </aside>

    <div class="main">
      <header class="topbar">
        <div>
          <h1>{{ currentTab.label }}</h1>
          <div class="sub">{{ currentTab.sub }}</div>
        </div>
        <div class="topbar-right">
          <div class="field">
            <select :value="route" @change="switchRoute(($event.target as HTMLSelectElement).value)">
              <option value="RT-28LP">RT-28LP · 28nm 逻辑</option>
              <option value="RT-40HV">RT-40HV · 40nm 高压</option>
            </select>
          </div>
          <div class="live"><span class="dot pulse"></span>MES 实时</div>
          <div class="clock">{{ clock }}</div>
          <button class="btn primary" @click="refresh" :disabled="loading">
            {{ loading ? '同步中…' : '刷新数据' }}
          </button>
        </div>
      </header>

      <section class="content" :class="{ 'content--twin': tab === 'twin' }">
        <OverviewView v-if="tab === 'overview'" :data="overview" :route="route" />
        <TwinView v-else-if="tab === 'twin'" :data="twin" />
        <ProcessFlowChart
          v-else-if="tab === 'flow'"
          :data="flow"
          :loading="loading"
          @select="(n) => (selected = n)"
        />
        <WipBoard v-else-if="tab === 'wip'" :steps="steps" :route="route" />
        <WaferMap v-else-if="tab === 'wafer'" :route="route" />
        <EquipmentBoard v-else />
      </section>
    </div>

    <!-- 工序节点详情抽屉 -->
    <div v-if="selected" class="drawer">
      <button class="close" @click="selected = null">×</button>
      <div style="font-size: 11px; color: var(--ink3); letter-spacing: .04em">{{ selected.id }}</div>
      <h3>{{ selected.name }}</h3>
      <div style="margin-top: 6px">
        <span class="pill" :class="selected.status === 'blocked' ? 'hold' : selected.status === 'busy' ? 'waiting' : 'running'">
          {{ selected.status === 'blocked' ? '缓存区已满' : selected.status === 'busy' ? '接近满载' : selected.status === 'idle' ? '空闲' : '正常流转' }}
        </span>
      </div>
      <div class="kv-list">
        <div class="kv-row"><span>工步序号</span><span>{{ selected.seq }} / {{ flow?.route.step_total }}</span></div>
        <div class="kv-row"><span>在制片数</span><span>{{ selected.wip }} 片</span></div>
        <div class="kv-row"><span>缓存区容量</span><span>{{ selected.cap }} 片</span></div>
        <div class="kv-row"><span>占用率</span><span>{{ (selected.ratio * 100).toFixed(1) }}%</span></div>
        <div class="kv-row"><span>理论周期</span><span>{{ selected.cycle_time_h }} h / 批</span></div>
        <div class="kv-row"><span>设备组</span><span>{{ selected.kind.toUpperCase() }}</span></div>
      </div>
      <p style="font-size: 11.5px; color: var(--ink3); line-height: 1.7; margin-top: 16px">
        占用率超过 100% 时该工步会阻塞上游投料，实际排产中通常通过调整派工优先级或临时加开设备缓解。
      </p>
    </div>
  </div>
</template>
