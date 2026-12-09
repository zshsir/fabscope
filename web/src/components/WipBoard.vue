<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api, type Lot } from '../api'

const props = defineProps<{ steps: { code: string; name: string }[]; route: string }>()

const items = ref<Lot[]>([])
const total = ref(0)
const loading = ref(false)
const q = ref('')
const step = ref('')
const status = ref('')

let timer: number | undefined

const stats = computed(() => ({
  total: total.value,
  hot: items.value.filter((i) => i.priority === 'hot').length,
  hold: items.value.filter((i) => i.status === 'hold').length,
  overdue: items.value.filter((i) => i.overdue).length,
}))

async function load() {
  loading.value = true
  try {
    const res = await api.wip({
      route: props.route,
      q: q.value,
      step: step.value,
      status: status.value,
      limit: 300,
    })
    items.value = res.items
    total.value = res.total
  } finally {
    loading.value = false
  }
}

watch(q, () => {
  window.clearTimeout(timer)
  timer = window.setTimeout(load, 260)
})
watch([step, status, () => props.route], load)
onMounted(load)

const PRIORITY_TEXT: Record<string, string> = { hot: '热批', normal: '常规', low: '低优' }
const STATUS_TEXT: Record<string, string> = { running: '加工中', hold: '阻塞', waiting: '待放行', done: '完成' }

function barColor(p: number) {
  if (p >= 90) return '#0f766e'
  if (p >= 50) return '#1a56db'
  return '#8d99ac'
}
</script>

<template>
  <div class="grid" style="gap: 14px">
    <div class="grid g-3">
      <div class="card" style="padding: 13px 16px">
        <div class="kpi-label">在制批次</div>
        <div class="kpi-value" style="font-size: 22px">{{ stats.total }}<span class="kpi-unit">批</span></div>
      </div>
      <div class="card" style="padding: 13px 16px">
        <div class="kpi-label">热批 / 阻塞</div>
        <div class="kpi-value" style="font-size: 22px">
          {{ stats.hot }}<span class="kpi-unit">/ {{ stats.hold }} 批</span>
        </div>
      </div>
      <div class="card" style="padding: 13px 16px">
        <div class="kpi-label">已超交期</div>
        <div class="kpi-value" style="font-size: 22px; color: var(--red)">{{ stats.overdue }}<span class="kpi-unit">批</span></div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>在制品明细</h2>
        <span class="hint">按优先级与进站时间排序</span>
        <div class="right">
          <div class="field">
            <input v-model="q" class="search-input" placeholder="搜索批次号…" />
          </div>
          <div class="field">
            <select v-model="step">
              <option value="">全部工步</option>
              <option v-for="s in props.steps" :key="s.code" :value="s.code">{{ s.code }} {{ s.name }}</option>
            </select>
          </div>
          <div class="field">
            <select v-model="status">
              <option value="">全部状态</option>
              <option value="running">加工中</option>
              <option value="hold">阻塞</option>
              <option value="waiting">待放行</option>
            </select>
          </div>
        </div>
      </div>

      <div class="tbl-wrap" style="max-height: calc(100vh - 330px)">
        <table class="tbl">
          <thead>
            <tr>
              <th>批次号</th>
              <th>产品</th>
              <th>当前工步</th>
              <th>流程进度</th>
              <th>片数</th>
              <th>优先级</th>
              <th>状态</th>
              <th>剩余交期</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="it in items" :key="it.lot_no">
              <td class="mono" style="color: var(--ink)">{{ it.lot_no }}</td>
              <td>{{ it.product }}</td>
              <td>
                <span class="mono" style="color: var(--ink2)">{{ it.step }}</span>
                <span style="color: var(--ink3); margin-left: 5px">{{ it.step_name }}</span>
              </td>
              <td>
                <div style="display: flex; align-items: center; gap: 8px">
                  <div class="bar"><i :style="{ width: it.progress + '%', background: barColor(it.progress) }"></i></div>
                  <span class="mono" style="color: var(--ink3)">{{ it.seq }}/{{ it.seq_total }}</span>
                </div>
              </td>
              <td class="mono">{{ it.wafers }}</td>
              <td><span class="pill" :class="it.priority">{{ PRIORITY_TEXT[it.priority] }}</span></td>
              <td>
                <span class="pill" :class="it.status">{{ STATUS_TEXT[it.status] }}</span>
                <span v-if="it.hold_reason" :title="it.hold_reason" style="color: var(--ink3); margin-left: 5px; font-size: 11px">?</span>
              </td>
              <td class="mono" :style="{ color: it.overdue ? 'var(--red)' : 'var(--ink2)' }">
                {{ it.overdue ? '已超期' : it.remain_h + ' h' }}
              </td>
            </tr>
            <tr v-if="!items.length && !loading">
              <td colspan="8" class="empty">没有匹配的批次</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
