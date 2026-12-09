import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  // 构建产物直接落到后端静态目录，一个进程同时提供 API 与页面
  base: './',
  build: {
    outDir: '../backend/app/webroot',
    emptyOutDir: true,
    // X6 与 ECharts 体积大且变更频率低，单独切块以便长期缓存
    rollupOptions: {
      output: {
        manualChunks: {
          x6: ['@antv/x6'],
          charts: ['echarts/core', 'echarts/charts', 'echarts/components', 'echarts/renderers'],
          three: ['three'],
          vue: ['vue'],
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8021', changeOrigin: true },
    },
  },
})
