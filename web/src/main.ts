import { createApp } from 'vue'
import App from './App.vue'
import './style.css'

// 运行时错误挂到 window 上：自动化截图与排障时，页面黑屏但控制台里只有一行红字，
// 看不到就等于没有。挂出来之后用 CDP 或控制台一行 JSON 就能读到。
declare global {
  interface Window {
    __bootError?: string
  }
}

const app = createApp(App)
app.config.errorHandler = (err) => {
  window.__bootError = String((err as Error)?.stack || err)
  // 同时打到控制台，DevTools 里仍然能看到
  console.error('[fabscope]', err)
}
window.addEventListener('error', (e) => {
  window.__bootError = String(e.error?.stack || e.message)
})

app.mount('#app')
