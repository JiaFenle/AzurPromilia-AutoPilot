import { useState } from 'react'
import {
  ArrowRight,
  Bot,
  CheckCircle2,
  Compass,
  Download,
  Egg,
  Gamepad2,
  Globe,
  History,
  Layers,
  Monitor,
  Moon,
  Pause,
  Play,
  Radio,
  RefreshCw,
  Route,
  Settings,
  Sparkles,
  Square,
  Sun,
  Swords,
  Workflow,
  Wrench,
} from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { api } from '@/lib/api'
import { eggThiefActive, eggThiefPhase } from '@/lib/egg-thief'
import { isTaskActive, runtimePresentation } from '@/lib/patrol-state'
import { PRODUCT_NAME, PRODUCT_VERSION } from '@/lib/product'
import {
  useAppearanceSet,
  useChildSessionLaunchGame,
  useChildSessionStatus,
  useEggs,
  useEngineCommand,
  useHealth,
  useMaps,
  useReports,
  useResourceSetup,
  useRoutes,
  useSightings,
} from '@/lib/queries'
import type { GithubUpdateCheckResponse } from '@/lib/types'
import { cn } from '@/lib/utils'
import { useEngine } from '@/stores/engine'
import { type Page, useUi } from '@/stores/ui'

/** 首页仪表盘（FlClash 风格：状态卡 + 快捷操作 + 实时数据条 + 快捷入口 + 环境就绪卡） */
export function HomePage() {
  const { connected, snapshot, bootError } = useEngine()
  const { mapId, setMapId, setPage, setRouteMode, setRoutesTab, setSettingsSection, showWorkflows, theme } = useUi()
  const health = useHealth()
  const maps = useMaps()
  const routes = useRoutes(mapId)
  const sightings = useSightings(mapId)
  const eggs = useEggs(mapId)
  const reports = useReports(mapId)
  const resources = useResourceSetup(true)
  const childSession = useChildSessionStatus()
  const launchGame = useChildSessionLaunchGame()
  const engineCmd = useEngineCommand()
  const setAppearance = useAppearanceSet()

  const [actionError, setActionError] = useState('')
  const [updateChecking, setUpdateChecking] = useState(false)
  const [updateInfo, setUpdateInfo] = useState<GithubUpdateCheckResponse | null>(null)
  const [updateError, setUpdateError] = useState('')

  const active = isTaskActive(snapshot)
  const recording = snapshot.recording_active === true
  const busy = active || recording
  const mode = runtimePresentation(health.data?.simulate)
  const error = snapshot.boot_error || bootError
  const currentMap = maps.data?.find((m) => m.id === mapId)

  const routeList = routes.data?.route_store?.routes ?? []
  const activeRoute = routeList.find((r) => r.id === routes.data?.route_store?.active_route_id)
  const sightingCount = sightings.data?.active_count ?? sightings.data?.count ?? 0
  const eggCount = eggs.data?.active_count ?? eggs.data?.count ?? 0
  const runCount = reports.data?.runs?.length ?? 0

  const resourceChecks = resources.data?.checks ?? []
  const resourceReadyCount = resourceChecks.filter((c) => c.available).length
  const resourceAllReady = resourceChecks.length > 0 && resourceReadyCount === resourceChecks.length

  const statusMeta = !connected
    ? { dot: 'bg-muted-foreground/50', label: '未连接后端', tone: 'neutral' as const, desc: '等待本地服务就绪或检查后台进程。' }
    : error
      ? { dot: 'bg-destructive', label: '引擎异常', tone: 'danger' as const, desc: error }
      : eggThiefActive(snapshot.egg_thief)
        ? { dot: 'bg-primary animate-pulse', label: `偷蛋大王 · ${eggThiefPhase(snapshot.egg_thief)}`, tone: 'primary' as const, desc: '专项任务正在执行，可随时切入地图查看轨迹。' }
        : snapshot.running
          ? { dot: 'bg-primary animate-pulse', label: mode.kind === 'demo' ? '演示运行中' : '任务运行中', tone: 'primary' as const, desc: snapshot.phase || '正在按当前线路执行自动化巡航。' }
          : snapshot.paused
            ? { dot: 'bg-warning', label: '已暂停', tone: 'warning' as const, desc: '任务处于暂停状态，可随时恢复或停止。' }
            : { dot: 'bg-emerald-500', label: mode.kind === 'demo' ? '界面演示待机' : '引擎就绪', tone: 'neutral' as const, desc: '一切准备就绪，可直接一键启动巡航、录制新线路或进入工作台。' }

  const runCommand = async (action: 'start' | 'pause' | 'resume' | 'stop') => {
    setActionError('')
    try {
      await engineCmd.mutateAsync(action)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : '指令执行失败，请重试。')
    }
  }

  const handleCheckUpdate = async () => {
    setUpdateChecking(true)
    setUpdateError('')
    try {
      const res = await api.updatesCheck()
      setUpdateInfo(res)
    } catch (err) {
      setUpdateError(err instanceof Error ? err.message : '检查更新失败')
    } finally {
      setUpdateChecking(false)
    }
  }

  const handleLaunchGame = async () => {
    setActionError('')
    if (!childSession.data?.config?.game_exe_path) {
      setSettingsSection('child-session')
      void setPage('settings')
      return
    }
    try {
      await launchGame.mutateAsync({})
    } catch (err) {
      setActionError(err instanceof Error ? err.message : '启动游戏失败，请检查后台子会话配置。')
    }
  }

  const openEditRoutes = () => {
    setRoutesTab('patrol')
    void setPage('routes')
  }

  const openQuickRecord = () => {
    setRouteMode('record')
    setRoutesTab('record')
    void setPage('routes')
  }

  const openSettings = (section: string) => {
    setSettingsSection(section)
    void setPage('settings')
  }

  const toggleTheme = () => {
    const next = theme === 'dark' ? 'light' : 'dark'
    setAppearance.mutate({ theme: next })
  }

  const taskEntries: { page: Page; title: string; desc: string; icon: typeof Compass; badge?: string }[] = [
    { page: 'patrol', title: '巡航', desc: '大地图自动巡航、奇波与奇波蛋探索', icon: Compass },
    { page: 'farm', title: '刷闪', desc: '定点/循环刷闪任务与围栏控制', icon: Swords, badge: 'Beta' },
    ...(showWorkflows
      ? [{ page: 'workflows' as Page, title: '任务编排', desc: '多任务串联队列、等待延迟与完成后自动关机', icon: Workflow, badge: 'Beta' }]
      : []),
    { page: 'eggthief', title: '偷蛋大王', desc: '奇波蛋专项摸取与状态追踪', icon: Egg, badge: 'Beta' },
    { page: 'mill', title: '实用工具', desc: '磨坊自动加工等实用辅助工具', icon: Wrench, badge: 'Beta' },
  ]

  const studioEntries: { page: Page; title: string; desc: string; icon: typeof Route; badge?: string }[] = [
    { page: 'routes', title: '线路与录制', desc: '统一管理巡航线路、刷闪线路与手动录制', icon: Route },
    { page: 'routehub', title: '线路库', desc: '社区共享线路，未来扩展为巡航与刷闪线路工坊', icon: Globe },
    { page: 'ai', title: 'AI 助手', desc: '路线建议、诊断问答与智能辅助', icon: Bot },
  ]

  return (
    <div className="h-full overflow-y-auto bg-background">
      <div className="mx-auto flex max-w-5xl flex-col gap-6 px-8 py-7">
        {/* 顶栏标题 + 地图切换 + 主题快捷切换 */}
        <header className="flex flex-wrap items-center justify-between gap-4">
          <div className="min-w-0 space-y-1">
            <div className="flex items-center gap-2.5">
              <h1 className="text-2xl font-semibold tracking-tight">{PRODUCT_NAME}</h1>
              <span className="rounded-full border border-border/70 bg-muted/50 px-2.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                {PRODUCT_VERSION}
              </span>
            </div>
            <p className="text-xs text-muted-foreground">
              总览工作台 · 状态监控、快捷启动与常用功能直达
            </p>
          </div>

          <div className="flex items-center gap-2.5">
            <div className="w-48">
              <Select
                aria-label="当前地图"
                value={mapId}
                disabled={busy || !maps.data?.length}
                placeholder="选择地图"
                options={(maps.data ?? []).map((m) => ({ value: m.id, label: m.name || m.id }))}
                onValueChange={(id) => void setMapId(id)}
              />
            </div>
            <Button
              variant="outline"
              size="sm"
              className="h-9 gap-1.5 rounded-xl"
              onClick={toggleTheme}
              disabled={setAppearance.isPending}
              title={theme === 'dark' ? '切换到浅色主题' : '切换到深色主题'}
            >
              {theme === 'dark' ? <Sun className="size-4" /> : <Moon className="size-4" />}
              <span className="text-xs">{theme === 'dark' ? '浅色' : '深色'}</span>
            </Button>
          </div>
        </header>

        {/* 主控制卡（FlClash 风格大圆角状态卡） */}
        <section className="rounded-2xl border border-border/70 bg-card p-6 shadow-xs">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0 flex-1 space-y-2">
              <div className="flex flex-wrap items-center gap-2.5">
                <span className={cn('size-2.5 shrink-0 rounded-full', statusMeta.dot)} />
                <span className="text-lg font-semibold tracking-tight">{statusMeta.label}</span>
                {currentMap && (
                  <span className="rounded-full bg-muted px-2.5 py-0.5 text-xs text-muted-foreground">
                    当前地图：{currentMap.name || currentMap.id}
                  </span>
                )}
                {activeRoute && (
                  <span className="rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-medium text-primary">
                    激活线路：{activeRoute.name || activeRoute.id}
                  </span>
                )}
              </div>
              <p className="text-sm text-muted-foreground">{statusMeta.desc}</p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {snapshot.running ? (
                <>
                  <Button
                    variant="outline"
                    className="gap-2 rounded-xl"
                    disabled={engineCmd.isPending}
                    onClick={() => void runCommand('pause')}
                  >
                    <Pause className="size-4" />
                    暂停任务
                  </Button>
                  <Button
                    variant="destructive"
                    className="gap-2 rounded-xl"
                    disabled={engineCmd.isPending}
                    onClick={() => void runCommand('stop')}
                  >
                    <Square className="size-4" />
                    停止
                  </Button>
                  <Button className="gap-2 rounded-xl" onClick={() => void setPage('patrol')}>
                    进入地图监控
                    <ArrowRight className="size-4" />
                  </Button>
                </>
              ) : snapshot.paused ? (
                <>
                  <Button
                    className="gap-2 rounded-xl"
                    disabled={engineCmd.isPending}
                    onClick={() => void runCommand('resume')}
                  >
                    <Play className="size-4" />
                    继续运行
                  </Button>
                  <Button
                    variant="destructive"
                    className="gap-2 rounded-xl"
                    disabled={engineCmd.isPending}
                    onClick={() => void runCommand('stop')}
                  >
                    <Square className="size-4" />
                    停止
                  </Button>
                </>
              ) : (
                <>
                  <Button
                    className="gap-2 rounded-xl"
                    disabled={!connected || busy || engineCmd.isPending}
                    onClick={() => void runCommand('start')}
                  >
                    <Play className="size-4" />
                    一键开始巡航
                  </Button>
                  <Button
                    variant="outline"
                    className="gap-2 rounded-xl"
                    disabled={busy}
                    onClick={openEditRoutes}
                  >
                    <Route className="size-4" />
                    编辑线路
                  </Button>
                  <Button
                    variant="outline"
                    className="gap-2 rounded-xl"
                    disabled={busy}
                    onClick={openQuickRecord}
                  >
                    <Radio className="size-4 text-rose-500" />
                    新建录制
                  </Button>
                  <Button
                    variant="outline"
                    className="gap-2 rounded-xl"
                    disabled={launchGame.isPending}
                    onClick={() => void handleLaunchGame()}
                  >
                    <Gamepad2 className="size-4" />
                    {childSession.data?.config?.game_exe_path ? '启动游戏' : '配置游戏启动'}
                  </Button>
                </>
              )}
            </div>
          </div>

          {actionError && (
            <p role="alert" className="mt-3 rounded-xl border border-destructive/30 bg-destructive/10 px-3.5 py-2 text-xs text-destructive">
              {actionError}
            </p>
          )}
        </section>

        {/* 4 卡实时概览条：发现 / 线路 / 记录 / 版本更新 */}
        <section className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
          <button
            type="button"
            onClick={() => void setPage('discoveries')}
            className="group flex flex-col justify-between rounded-2xl border border-border/70 bg-card p-4 text-left transition-all hover:border-primary/40 hover:shadow-xs"
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-muted-foreground">发现成果</span>
              <Sparkles className="size-4 text-primary" />
            </div>
            <div className="mt-3 flex items-baseline gap-2">
              <span className="text-2xl font-semibold tracking-tight">{sightingCount + eggCount}</span>
              <span className="text-xs text-muted-foreground">
                奇波 {sightingCount} · 蛋 {eggCount}
              </span>
            </div>
            <div className="mt-2 flex items-center gap-1 text-[11px] text-muted-foreground group-hover:text-primary">
              查看发现清单 <ArrowRight className="size-3" />
            </div>
          </button>

          <button
            type="button"
            onClick={() => void setPage('routes')}
            className="group flex flex-col justify-between rounded-2xl border border-border/70 bg-card p-4 text-left transition-all hover:border-primary/40 hover:shadow-xs"
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-muted-foreground">本地线路</span>
              <Route className="size-4 text-primary" />
            </div>
            <div className="mt-3 flex items-baseline gap-2">
              <span className="text-2xl font-semibold tracking-tight">{routeList.length}</span>
              <span className="truncate text-xs text-muted-foreground">
                {activeRoute ? `当前：${activeRoute.name || activeRoute.id}` : '条可用线路'}
              </span>
            </div>
            <div className="mt-2 flex items-center gap-1 text-[11px] text-muted-foreground group-hover:text-primary">
              管理与录制线路 <ArrowRight className="size-3" />
            </div>
          </button>

          <button
            type="button"
            onClick={() => void setPage('history')}
            className="group flex flex-col justify-between rounded-2xl border border-border/70 bg-card p-4 text-left transition-all hover:border-primary/40 hover:shadow-xs"
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-muted-foreground">历史记录</span>
              <History className="size-4 text-primary" />
            </div>
            <div className="mt-3 flex items-baseline gap-2">
              <span className="text-2xl font-semibold tracking-tight">{runCount}</span>
              <span className="text-xs text-muted-foreground">次运行报告</span>
            </div>
            <div className="mt-2 flex items-center gap-1 text-[11px] text-muted-foreground group-hover:text-primary">
              复盘轨迹与产出 <ArrowRight className="size-3" />
            </div>
          </button>

          <div className="flex flex-col justify-between rounded-2xl border border-border/70 bg-card p-4">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-muted-foreground">版本与更新</span>
              <Download className="size-4 text-primary" />
            </div>
            <div className="mt-2.5 space-y-1">
              <div className="flex items-center gap-2">
                <span className="font-mono text-base font-semibold">{PRODUCT_VERSION}</span>
                {updateInfo?.has_update && (
                  <Badge tone="warning">有新版本 {updateInfo.latest_version}</Badge>
                )}
                {updateInfo && !updateInfo.has_update && (
                  <Badge tone="neutral">已是最新</Badge>
                )}
              </div>
              {updateError && <p className="truncate text-[11px] text-destructive">{updateError}</p>}
            </div>
            <div className="mt-2.5 flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                className="h-7 gap-1.5 rounded-lg px-2.5 text-xs"
                disabled={updateChecking}
                onClick={() => void handleCheckUpdate()}
              >
                <RefreshCw className={cn('size-3', updateChecking && 'animate-spin')} />
                {updateChecking ? '检查中…' : '检查更新'}
              </Button>
              {updateInfo?.has_update && (
                <Button
                  size="sm"
                  className="h-7 rounded-lg px-2.5 text-xs"
                  onClick={() => openSettings('about')}
                >
                  前往更新
                </Button>
              )}
            </div>
          </div>
        </section>

        {/* 快捷入口：任务中心 */}
        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold tracking-tight text-foreground">任务中心</h2>
            <span className="text-xs text-muted-foreground">点击直接进入对应工作面板</span>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {taskEntries.map((item) => {
              const Icon = item.icon
              return (
                <button
                  key={item.page}
                  type="button"
                  onClick={() => void setPage(item.page)}
                  className="group flex items-start gap-3.5 rounded-2xl border border-border/70 bg-card p-4 text-left transition-all hover:border-primary/40 hover:bg-accent/30"
                >
                  <div className="grid size-10 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary transition-transform group-hover:scale-105">
                    <Icon className="size-5" />
                  </div>
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium text-foreground">{item.title}</span>
                      {item.badge && (
                        <span className="rounded-full border border-border/70 bg-muted/60 px-1.5 py-[1px] text-[10px] text-muted-foreground">
                          {item.badge}
                        </span>
                      )}
                    </div>
                    <p className="line-clamp-2 text-xs leading-relaxed text-muted-foreground">{item.desc}</p>
                  </div>
                </button>
              )
            })}
          </div>
        </section>

        {/* 快捷入口：工坊与工具 */}
        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold tracking-tight text-foreground">工坊与生态</h2>
            <span className="text-xs text-muted-foreground">本地制作、社区线路库与智能辅助</span>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {studioEntries.map((item) => {
              const Icon = item.icon
              return (
                <button
                  key={item.page}
                  type="button"
                  onClick={() => void setPage(item.page)}
                  className="group flex flex-col gap-2.5 rounded-2xl border border-border/70 bg-card p-4 text-left transition-all hover:border-primary/40 hover:bg-accent/30"
                >
                  <div className="flex items-center justify-between">
                    <div className="grid size-9 place-items-center rounded-xl bg-muted text-foreground group-hover:bg-primary/10 group-hover:text-primary">
                      <Icon className="size-[18px]" />
                    </div>
                    {item.badge && (
                      <span className="rounded-full border border-border/70 bg-muted/60 px-1.5 py-[1px] text-[10px] text-muted-foreground">
                        {item.badge}
                      </span>
                    )}
                  </div>
                  <div className="space-y-1">
                    <div className="text-sm font-medium text-foreground">{item.title}</div>
                    <p className="line-clamp-2 text-xs leading-relaxed text-muted-foreground">{item.desc}</p>
                  </div>
                </button>
              )
            })}
          </div>
        </section>

        {/* 环境与系统就绪卡 */}
        <section className="grid grid-cols-1 gap-3.5 md:grid-cols-3">
          <button
            type="button"
            onClick={() => openSettings('resources')}
            className="flex items-center justify-between gap-3 rounded-2xl border border-border/70 bg-card px-4 py-3.5 text-left transition-colors hover:border-primary/40"
          >
            <div className="flex min-w-0 items-center gap-3">
              <div className="grid size-9 shrink-0 place-items-center rounded-xl bg-muted">
                <Layers className="size-4 text-foreground" />
              </div>
              <div className="min-w-0">
                <div className="text-sm font-medium">运行资源</div>
                <div className="truncate text-xs text-muted-foreground">
                  {resourceChecks.length > 0
                    ? resourceAllReady
                      ? `全部 ${resourceChecks.length} 项资源已就绪`
                      : `${resourceReadyCount}/${resourceChecks.length} 项已就绪`
                    : '查看底图与模型资源状态'}
                </div>
              </div>
            </div>
            {resourceAllReady ? (
              <CheckCircle2 className="size-4 shrink-0 text-emerald-500" />
            ) : (
              <ArrowRight className="size-4 shrink-0 text-muted-foreground" />
            )}
          </button>

          <button
            type="button"
            onClick={() => openSettings('child-session')}
            className="flex items-center justify-between gap-3 rounded-2xl border border-border/70 bg-card px-4 py-3.5 text-left transition-colors hover:border-primary/40"
          >
            <div className="flex min-w-0 items-center gap-3">
              <div className="grid size-9 shrink-0 place-items-center rounded-xl bg-muted">
                <Monitor className="size-4 text-foreground" />
              </div>
              <div className="min-w-0">
                <div className="text-sm font-medium">后台子会话</div>
                <div className="truncate text-xs text-muted-foreground">
                  {childSession.data
                    ? childSession.data.mode === 'child'
                      ? `子会话模式 · ${childSession.data.state === 'ready' ? '已连接' : childSession.data.state}`
                      : '本地桌面模式'
                    : '配置独立后台运行环境'}
                </div>
              </div>
            </div>
            <ArrowRight className="size-4 shrink-0 text-muted-foreground" />
          </button>

          <button
            type="button"
            onClick={() => openSettings('appearance')}
            className="flex items-center justify-between gap-3 rounded-2xl border border-border/70 bg-card px-4 py-3.5 text-left transition-colors hover:border-primary/40"
          >
            <div className="flex min-w-0 items-center gap-3">
              <div className="grid size-9 shrink-0 place-items-center rounded-xl bg-muted">
                <Settings className="size-4 text-foreground" />
              </div>
              <div className="min-w-0">
                <div className="text-sm font-medium">偏好与分组设置</div>
                <div className="truncate text-xs text-muted-foreground">
                  通用 / 巡航与飞控 / 刷闪与工具 / 系统维护
                </div>
              </div>
            </div>
            <ArrowRight className="size-4 shrink-0 text-muted-foreground" />
          </button>
        </section>
      </div>
    </div>
  )
}
