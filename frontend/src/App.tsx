import { useEngine } from '@/stores/engine'
import { useEggThiefUi } from '@/stores/eggThief'
import { useRefreshCycle } from '@/lib/useRefreshCycle'
import { eggThiefActive } from '@/lib/egg-thief'
import { useQueryClient } from '@tanstack/react-query'
import { Component, useEffect, useState, type CSSProperties, type ReactNode, lazy, Suspense } from 'react'
import { DesktopTitleBar } from '@/components/shell/DesktopTitleBar'
import { Rail } from '@/components/shell/Rail'
import { Button } from '@/components/ui/button'
import { DialogHost } from '@/components/ui/dialog'
import { MapOverlay } from '@/features/map/MapOverlay'
import { MapView } from '@/features/map/MapView'
import { PatrolPanel } from '@/features/patrol/PatrolPanel'
import { useAppearanceSync, useUiPreferencesSync } from '@/lib/useAppearance'
import { useEngineStream } from '@/lib/useEngineStream'
import { useDesktopCloseGuard } from '@/lib/useDesktopCloseGuard'
import { cn } from '@/lib/utils'
import { MAP_PAGES, type Page, useUi } from '@/stores/ui'

/* 布局（DESIGN.md §3）：导航轨 72px | 常驻地图（flex-1）| 任务面板 400px。
 * 设置页整页覆盖在地图之上；地图只隐藏不卸载，返回时不必重建 Leaflet、重拉瓦片。 */

const HomePage = lazy(() => import('@/features/home/HomePage').then((module) => ({ default: module.HomePage })))
const WorkflowsPage = lazy(() => import('@/features/workflows/WorkflowsPage').then((module) => ({ default: module.WorkflowsPage })))
const Terrain3DPage = lazy(() => import('@/features/terrain/Terrain3DPage').then((module) => ({ default: module.Terrain3DPage })))
const RouteHubPage = lazy(() => import('@/features/routes/RouteHubPage').then((module) => ({ default: module.RouteHubPage })))
const AiAssistantPage = lazy(() => import('@/features/ai/AiAssistantPage').then((module) => ({ default: module.AiAssistantPage })))
const SettingsPage = lazy(() => import('@/features/settings/SettingsPage').then((module) => ({ default: module.SettingsPage })))

// 非首屏侧边面板按需加载，显著压缩首屏主包体积与 WebView2 冷启动解析耗时
const DiscoveriesPanel = lazy(() => import('@/features/discoveries/DiscoveriesPanel').then((module) => ({ default: module.DiscoveriesPanel })))
const EggThiefPanel = lazy(() => import('@/features/egg-thief/EggThiefPanel').then((module) => ({ default: module.EggThiefPanel })))
const GatheringPanel = lazy(() => import('@/features/gathering/GatheringPanel').then((module) => ({ default: module.GatheringPanel })))
const HistoryPanel = lazy(() => import('@/features/history/HistoryPanel').then((module) => ({ default: module.HistoryPanel })))
const MillPanel = lazy(() => import('@/features/mill/MillPanel').then((module) => ({ default: module.MillPanel })))
const RoutesPanel = lazy(() => import('@/features/routes/RoutesPanel').then((module) => ({ default: module.RoutesPanel })))

function PanelLoadingFallback() {
  return (
    <div role="status" aria-label="加载面板" className="flex h-full flex-col gap-3 p-4">
      <div className="h-7 w-2/5 animate-pulse rounded-md bg-muted/70" />
      <div className="h-24 w-full animate-pulse rounded-xl bg-muted/50" />
      <div className="h-16 w-full animate-pulse rounded-xl bg-muted/40" />
    </div>
  )
}

// 边界仅包住非首屏整页；加载失败仍可回巡航暂停/停止，全局停止始终在 Rail。
class DeferredPageBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    if (this.state.failed) return (
      <div role="alert" className="flex h-full flex-col items-center justify-center gap-3 p-6 text-sm">
        <p>页面模块加载失败，请停止任务后刷新页面重试。</p>
        <p className="text-xs text-muted-foreground">可返回巡航暂停或停止，也可使用侧栏的全局停止。</p>
        <Button variant="outline" onClick={() => void useUi.getState().setPage('patrol')}>返回巡航</Button>
      </div>
    )
    return this.props.children
  }
}

function TaskPanel({ page }: { page: Page }) {
  switch (page) {
    case 'patrol':
      return <PatrolPanel purpose="patrol" />
    case 'farm':
      return <PatrolPanel purpose="farm" />
    case 'discoveries':
      return <DiscoveriesPanel />
    case 'eggthief':
      return <EggThiefPanel />
    case 'gathering':
      return <GatheringPanel />
    case 'routes':
      return <RoutesPanel />
    case 'shinylab':
      return <RoutesPanel />
    case 'history':
      return <HistoryPanel />
    default:
      return null
  }
}

export default function App() {
  useEngineStream()
  useDesktopCloseGuard()
  useAppearanceSync()
  useUiPreferencesSync()
  const qc = useQueryClient()
  const patrolMapId = useEngine((s) => eggThiefActive(s.snapshot.egg_thief) ? s.snapshot.egg_thief?.map_id ?? null : ((s.snapshot.running || s.snapshot.paused || s.snapshot.enabled || s.snapshot.preparing) ? s.snapshot.patrol?.active_plan?.map_id ?? null : null))
  const { page, panelOpen, navCollapsed, pinnedMode, mapId, syncPatrolMapId } = useUi()
  const refreshCycle = useRefreshCycle()
  useEffect(() => useEggThiefUi.getState().scope(mapId, refreshCycle), [mapId, refreshCycle])
  useEffect(() => {
    if (!patrolMapId || patrolMapId === mapId) return
    syncPatrolMapId(patrolMapId)
    void qc.invalidateQueries({ queryKey: ['config'] })
  }, [patrolMapId, mapId, syncPatrolMapId, qc])
  const [workflowActive, setWorkflowActive] = useState(false)
  const onMap = MAP_PAGES.includes(page)

  return (
    <div
      className="flex h-full flex-col overflow-hidden bg-chrome"
      // 侧栏宽度供运行诊断抽屉等 fixed 元素对齐（RuntimeTools）
      style={{ '--nav-w': pinnedMode ? '0px' : (navCollapsed ? '60px' : '196px') } as CSSProperties}
    >
      <DialogHost />
      <DesktopTitleBar />
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {!pinnedMode && <Rail workflowActive={workflowActive} />}
        {/* 内容卡：灰色外框里的白色圆角面，地图、任务面板和整页设置都在卡内裁切 */}
        <div className={cn('relative flex min-w-0 flex-1 overflow-hidden bg-background', !pinnedMode && 'rounded-l-xl border-t border-l border-border/70')}>
          <section className={cn('relative min-w-0 flex-1', !onMap && 'invisible')}>
            <div className="absolute inset-0">
              <MapView />
            </div>
            <MapOverlay />
          </section>
          <aside
            className={cn(
              'shrink-0 overflow-hidden border-l bg-background transition-[width] duration-[220ms] ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
              onMap && panelOpen ? 'w-[400px]' : 'w-0 border-l-0',
            )}
          >
            <div className="flex h-full w-[400px] flex-col">
              <div className="min-h-0 flex-1">
                <Suspense fallback={<PanelLoadingFallback />}>
                  <div key={page} className="ui-panel-enter h-full">
                    <TaskPanel page={page} />
                  </div>
                </Suspense>
              </div>
            </div>
          </aside>
          {(page === 'workflows' || workflowActive) && (
            <div className="absolute inset-0 z-[600] bg-background" hidden={page !== 'workflows'}>
              <DeferredPageBoundary key="workflows">
                <Suspense fallback={<div role="status" className="grid h-full place-items-center text-sm text-muted-foreground">加载任务编排…</div>}>
                  <WorkflowsPage onActive={setWorkflowActive} />
                </Suspense>
              </DeferredPageBoundary>
            </div>
          )}
          {(page === 'home' || page === 'mill' || page === 'settings' || page === 'terrain3d' || page === 'routehub' || page === 'ai') && (
            <div key={page} className="ui-page-enter absolute inset-0 z-[600] bg-background">
              <DeferredPageBoundary key={page}>
                <Suspense fallback={<div role="status" className="grid h-full place-items-center text-sm text-muted-foreground">加载页面…</div>}>
                  {page === 'home'
                    ? <HomePage />
                    : page === 'mill'
                      ? <MillPanel />
                      : page === 'terrain3d'
                        ? <Terrain3DPage />
                        : page === 'routehub'
                          ? <RouteHubPage />
                          : page === 'ai'
                            ? <AiAssistantPage />
                            : <SettingsPage />}
                </Suspense>
              </DeferredPageBoundary>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
