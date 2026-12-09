/**
 * X6 自定义形状注册。
 *
 * 放在模块作用域而不是 <script setup> 里，是因为 script setup 的顶层代码
 * 每个组件实例都会执行一次；重复注册虽然带 overwrite 不会报错，但会反复
 * 重建 shapeMaps 条目，属于无谓开销，也容易在热更新时出现状态残留。
 */
import { Shape } from '@antv/x6'
import type { FlowNode } from '../api'

export const KIND_LABEL: Record<string, string> = {
  clean: '清洗',
  depo: '沉积',
  litho: '光刻',
  etch: '刻蚀',
  implant: '注入',
  cmp: '研磨',
  metro: '量测',
}

const STATUSES = ['normal', 'busy', 'blocked', 'idle'] as const

let registered = false

export function registerFabShapes(): void {
  if (registered) return
  registered = true

  for (const st of STATUSES) {
    Shape.HTML.register({
      shape: `fab-${st}`,
      html: (cell) => {
        const n = cell.getData() as FlowNode
        const el = document.createElement('div')
        el.className = `fab-node st-${n.status}`
        el.dataset.id = n.id
        el.innerHTML = `
          <div class="row1">
            <span class="code">${n.id}</span>
            <span class="kind">${KIND_LABEL[n.kind] || n.kind}</span>
          </div>
          <div class="name">${n.name}</div>
          <div class="wip">WIP <b>${n.wip}</b> / ${n.cap} 片</div>
          <div class="meter" style="width:${Math.min(100, n.ratio * 100)}%"></div>
        `
        return el
      },
    })
  }
}
