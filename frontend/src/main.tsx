import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { TooltipProvider } from '@/components/ui/tooltip'
import { api } from '@/lib/api'
import { useUi } from '@/stores/ui'
import App from './App'
import { GameMapOverlay } from './features/discoveries/GameMapOverlay'
import './index.css'

const queryClient = new QueryClient({
  defaultOptions: {
    // 本机后端，失败多半是后端还在启动；重试两次足够
    queries: { retry: 2, refetchOnWindowFocus: false },
  },
})

const isGameMapOverlay = new URLSearchParams(window.location.search).get('view') === 'game-map'

// 首屏立即并行预取地图列表、当前地图几何与瓦片元数据，并预热 z0 粗底图，消除 UI 渲染后再逐层拉地图的串行瀑布
if (!isGameMapOverlay) {
  void queryClient
    .fetchQuery({ queryKey: ['maps'], queryFn: api.maps, staleTime: Infinity })
    .then((maps) => {
      if (!Array.isArray(maps) || !maps.length) return
      const storedId = useUi.getState().mapId
      const target = maps.find((m) => m.id === storedId) ?? maps[0]
      if (!target?.id) return
      const mid = target.id
      const rev = target.revision ?? ''
      void queryClient.prefetchQuery({
        queryKey: ['geometry', mid, rev],
        queryFn: () => api.geometry(mid, rev),
        staleTime: Infinity,
      })
      void queryClient
        .fetchQuery({
          queryKey: ['tiles', mid, rev],
          queryFn: () => api.tiles(mid, rev),
          staleTime: Infinity,
        })
        .then((meta) => {
          if (!meta?.available || (meta.min_z ?? 0) !== 0) return
          const gen = (meta.display_revision ?? meta.revision ?? '').split(':')[0]
          const z0 = api.tileUrl(mid, gen).replace('{z}', '0').replace('{x}', '0').replace('{y}', '0')
          const img = new Image()
          img.decoding = 'async'
          img.src = z0
        })
        .catch(() => {})
    })
    .catch(() => {})
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <TooltipProvider delayDuration={300}>
        {isGameMapOverlay ? <GameMapOverlay /> : <App />}
      </TooltipProvider>
    </QueryClientProvider>
  </StrictMode>,
)
