<script setup lang="ts">
/**
 * 孪生副驾：一句话 → 场景动作。
 *
 * 这一屏的核心不是聊天框，是"说一句，三维场景自己动起来"。
 * 所以聊天记录只保留最近几轮（它是动作的说明书，不是对话产品），
 * 重点展示每条回答触发了哪些动作、命中了哪些真实对象。
 *
 * 分层：
 * - 问句 → POST /api/copilot/ask → {answer, ops[]}
 * - ops 由父组件执行（它持有 TwinView 的 ref，场景能力不外泄）
 * - 本组件只负责输入、渲染回答、把 followups 变成可点的芯片
 */
import { nextTick, onMounted, ref, watch } from 'vue'
import { api, type CopilotReply, type CopilotStatus, type CopilotSuggestion } from '../api'

const props = defineProps<{ route: string; open: boolean; preset?: string }>()
const emit = defineEmits<{
  (e: 'apply', reply: CopilotReply): void
  (e: 'close'): void
  (e: 'consumed'): void
}>()

interface Turn {
  id: number
  question: string
  reply: CopilotReply | null
  pending: boolean
  error: string
  typed: string
}

const turns = ref<Turn[]>([])
const input = ref('')
const busy = ref(false)
const chips = ref<CopilotSuggestion[]>([])
const status = ref<CopilotStatus | null>(null)
const scroller = ref<HTMLDivElement>()
let seq = 0
let typeTimer: number | undefined

const INTENT_CN: Record<string, string> = {
  zone_focus: '分区聚焦',
  tool_focus: '机台下钻',
  scenario: '停机推演',
  bottleneck: '瓶颈定位',
  down: '停机巡检',
  hot: '热批追踪',
  group_focus: '设备组聚焦',
  busiest: '机台排位',
  yield: '良率归因',
  camera: '视角控制',
  lot: '批次定位',
  fallback: '未能识别',
  llm: '大模型规划',
}

async function loadChips() {
  try {
    const r = await api.suggestions(props.route)
    chips.value = r.items
  } catch {
    chips.value = []
  }
}

onMounted(async () => {
  loadChips()
  try {
    status.value = await api.copilotStatus()
  } catch {
    status.value = null
  }
})

watch(
  () => props.route,
  () => {
    turns.value = []
    loadChips()
  }
)

// 外部预置问句：机台侧栏的「问问副驾」把问题递过来，这里代用户发出去。
// 用 consumed 立刻回执并清空，否则用户手动清空侧栏后再点同一句会被吞掉。
watch(
  () => props.preset,
  (q) => {
    if (!q) return
    emit('consumed')
    void send(q)
  }
)

watch(
  () => props.open,
  (v) => {
    if (v) nextTick(() => input.value ||= '')
  }
)

function scrollToEnd() {
  nextTick(() => {
    const el = scroller.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

/** 打字机：不是为了炫技，是让"这段话是刚推出来的"这件事有节奏感；
    60 字以内的短答直接整段上，避免用户等一个本来就没有悬念的动画。 */
function typeOut(turn: Turn) {
  const full = turn.reply?.answer ?? ''
  if (full.length <= 60) {
    turn.typed = full
    scrollToEnd()
    return
  }
  let i = 0
  window.clearInterval(typeTimer)
  typeTimer = window.setInterval(() => {
    i += 2
    turn.typed = full.slice(0, i)
    if (i >= full.length) {
      turn.typed = full
      window.clearInterval(typeTimer)
    }
    scrollToEnd()
  }, 18)
}

async function send(text?: string) {
  const q = (text ?? input.value).trim()
  if (!q || busy.value) return
  input.value = ''
  busy.value = true
  const turn: Turn = { id: ++seq, question: q, reply: null, pending: true, error: '', typed: '' }
  turns.value.push(turn)
  if (turns.value.length > 6) turns.value.shift()
  scrollToEnd()
  try {
    const reply = await api.ask(props.route, q)
    turn.reply = reply
    turn.pending = false
    typeOut(turn)
    emit('apply', reply)
    scrollToEnd()
  } catch (e) {
    turn.pending = false
    turn.error = e instanceof Error ? e.message : '请求失败'
    scrollToEnd()
  } finally {
    busy.value = false
  }
}

function opText(op: Record<string, unknown>): string {
  switch (op.op) {
    case 'camera':
      return op.mode === 'overview'
        ? '镜头 → 全景'
        : op.mode === 'top'
          ? '镜头 → 俯视'
          : `镜头 → ${String(op.target ?? '')}`
    case 'select':
      return op.tool ? `选中机台 ${String(op.tool)}` : '取消选中'
    case 'highlight': {
      const n = ((op.tools as string[]) ?? []).length + ((op.steps as string[]) ?? []).length
      return `${op.level === 'error' ? '风险标记' : op.level === 'warn' ? '影响面标记' : '关注标记'} × ${n}`
    }
    case 'scenario':
      return `推演「${String(op.label ?? '')}」`
    case 'scenario_clear':
      return '清除推演'
    case 'route':
      return `切换路线 ${String(op.value ?? '')}`
    default:
      return String(op.op)
  }
}

function onKeydown(ev: KeyboardEvent) {
  if (ev.key === 'Enter' && !ev.shiftKey) {
    ev.preventDefault()
    send()
  }
}
</script>

<template>
  <aside class="copilot" :class="{ collapsed: !open }">
    <header class="cp-head">
      <div class="cp-title">
        <span class="cp-spark"></span>
        <div>
          <b>孪生副驾</b>
          <i>{{ status?.llm ? '大模型规划 · 规则兜底' : '规则引擎 · 离线可跑' }}</i>
        </div>
      </div>
      <button class="cp-icon" title="收起" @click="emit('close')">—</button>
    </header>

    <div ref="scroller" class="cp-body">
      <div v-if="!turns.length" class="cp-hello">
        <p>
          用一句话驱动这座车间。我会把镜头推过去、把相关机台圈出来，
          或者按你的假设推演影响面——所有数字都来自当前这条产线的真实在制。
        </p>
        <div class="cp-chips">
          <button v-for="(c, i) in chips" :key="i" :title="c.hint" @click="send(c.label)">
            <b>{{ c.label }}</b>
            <em v-if="c.hint">{{ c.hint }}</em>
          </button>
        </div>
      </div>

      <div v-for="t in turns" :key="t.id" class="cp-turn">
        <div class="cp-q"><span>{{ t.question }}</span></div>

        <div v-if="t.pending" class="cp-a pending">
          <span class="cp-typing"><i></i><i></i><i></i></span>
          正在读产线数据…
        </div>

        <div v-else-if="t.error" class="cp-a error">请求失败：{{ t.error }}</div>

        <div v-else-if="t.reply" class="cp-a">
          <div class="cp-meta">
            <span class="cp-intent">{{ INTENT_CN[t.reply.intent] ?? t.reply.intent }}</span>
            <span class="cp-engine" :class="t.reply.engine">{{ t.reply.engine === 'llm' ? 'LLM' : 'RULE' }}</span>
          </div>
          <p class="cp-text">{{ t.typed }}</p>

          <!-- 证据卡：回答里的每个数字都得能指回这张卡，否则就是"AI 在讲故事" -->
          <div v-if="t.reply.cards.length" class="cp-cards">
            <div v-for="(c, ci) in t.reply.cards" :key="ci" class="cp-card">
              <div class="cp-card-t">{{ c.title }}</div>
              <div v-if="c.rows?.length" class="cp-rows">
                <div v-for="(r, ri) in c.rows" :key="ri" class="cp-row">
                  <span>{{ r[0] }}</span><b>{{ r[1] }}</b>
                </div>
              </div>
              <div v-if="c.bars?.length" class="cp-bars">
                <div v-for="(b, bi) in c.bars" :key="bi" class="cp-bar">
                  <span class="cp-bar-l">{{ b.label }}</span>
                  <i><em :style="{ width: Math.min(100, b.ratio * 100) + '%', background: b.color }"></em></i>
                  <span class="cp-bar-v">{{ b.value }}</span>
                </div>
              </div>
              <div v-if="c.chips?.length" class="cp-chips tiny">
                <span v-for="(l, li) in c.chips" :key="li">{{ l }}</span>
              </div>
            </div>
          </div>

          <div v-if="t.reply.ops.length" class="cp-ops">
            <div v-for="(op, i) in t.reply.ops" :key="i" class="cp-op">
              <span class="cp-op-i">{{ i + 1 }}</span>{{ opText(op as unknown as Record<string, unknown>) }}
            </div>
          </div>

          <div v-if="t.reply.trace.length" class="cp-trace">
            <span v-for="(tr, i) in t.reply.trace" :key="i">{{ tr }}</span>
          </div>

          <div v-if="t.reply.followups.length" class="cp-chips small">
            <button v-for="f in t.reply.followups" :key="f" @click="send(f)">{{ f }}</button>
          </div>
        </div>
      </div>
    </div>

    <footer class="cp-foot">
      <textarea
        v-model="input"
        rows="2"
        placeholder="例：ETCH-03 停机 4 小时会影响哪些批次？"
        :disabled="busy"
        @keydown="onKeydown"
      ></textarea>
      <button class="cp-send" :disabled="busy || !input.trim()" @click="send()">
        {{ busy ? '…' : '执行' }}
      </button>
    </footer>
  </aside>
</template>
