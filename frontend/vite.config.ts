import path from 'node:path'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// 开发期：python app_desktop.py --serve-only（后端 8765）+ npm run dev（5173），
// /api 与 WebSocket 都代理到后端；浏览器打开 http://localhost:5173/?t=dev（需 KIBO_TOKEN=dev）。
const API = process.env.KIBO_API ?? 'http://127.0.0.1:8765'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { '@': path.resolve(__dirname, 'src') } },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      // changeOrigin：让后端看到 127.0.0.1 的 Host，通过本机 Host 校验
      '/api': { target: API, changeOrigin: true, ws: true },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (/[\\/]node_modules[\\/](react|react-dom|scheduler)[\\/]/.test(id)) return 'react'
          if (/[\\/]node_modules[\\/](@tanstack[\\/]react-query|zustand)[\\/]/.test(id)) return 'query'
          if (/[\\/]node_modules[\\/]lucide-react[\\/]/.test(id)) return 'icons'
          if (/[\\/]node_modules[\\/]leaflet[\\/]/.test(id)) return 'map'
          if (/[\\/]node_modules[\\/](radix-ui|@radix-ui|class-variance-authority|clsx|tailwind-merge)[\\/]/.test(id)) return 'ui'
          return undefined
        },
      },
    },
  },
})
