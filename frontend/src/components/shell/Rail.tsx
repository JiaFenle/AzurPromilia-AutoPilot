import { Bot, Compass, Egg, Globe, History, Home, Mountain, PanelLeftClose, PanelLeftOpen, Route, Sparkles, Sprout, Swords, Workflow, Wrench } from 'lucide-react'
import type { ComponentType } from 'react'
import { Tip } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { PRODUCT_NAME, PRODUCT_VERSION_SHORT } from '@/lib/product'
import { eggThiefActive } from '@/lib/egg-thief'
import { RuntimeTools } from '@/features/patrol/RuntimeTools'
import { useEngine } from '@/stores/engine'
import { type Page, useUi } from '@/stores/ui'
import { BrandMark } from './BrandMark'
import { BrandWordmark } from './BrandWordmark'

// 悬停/聚焦静默预加载懒加载模块（会话级去重），兼顾冷启动速度与零骨架屏切页体验
const prefetchedPages = new Set<Page>()
const PAGE_PREFETCHERS: Partial<Record<Page, () => Promise<unknown>>> = {
  home: () => import('@/features/home/HomePage'),
  workflows: () => import('@/features/workflows/WorkflowsPage'),
  terrain3d: () => import('@/features/terrain/Terrain3DPage'),
  routehub: () => import('@/features/routes/RouteHubPage'),
  ai: () => import('@/features/ai/AiAssistantPage'),
  settings: () => import('@/features/settings/SettingsPage'),
  discoveries: () => import('@/features/discoveries/DiscoveriesPanel'),
  eggthief: () => import('@/features/egg-thief/EggThiefPanel'),
  gathering: () => import('@/features/gathering/GatheringPanel'),
  history: () => import('@/features/history/HistoryPanel'),
  mill: () => import('@/features/mill/MillPanel'),
  routes: () => import('@/features/routes/RoutesPanel'),
}

function prefetchPage(page: Page) {
  if (prefetchedPages.has(page)) return
  const loader = PAGE_PREFETCHERS[page]
  if (!loader) return
  prefetchedPages.add(page)
  void loader().catch(() => {
    prefetchedPages.delete(page)
  })
}

type Icon = ComponentType<{ className?: string; strokeWidth?: number }>
const GROUPS: { title: string; items: { page: Page; label: string; icon: Icon; beta?: boolean }[] }[] = [
  {
    title: '总览',
    items: [
      { page: 'home', label: '首页', icon: Home, beta: true },
    ],
  },
  {
    title: '任务',
    items: [
      { page: 'patrol', label: '巡航', icon: Compass },
      { page: 'farm', label: '刷闪', icon: Swords, beta: true },
      { page: 'workflows', label: '任务编排', icon: Workflow, beta: true },
      { page: 'gathering', label: '采集', icon: Sprout },
      { page: 'eggthief', label: '偷蛋大王', icon: Egg, beta: true },
      { page: 'mill', label: '实用工具', icon: Wrench, beta: true },
    ],
  },
  {
    title: '成果',
    items: [
      { page: 'discoveries', label: '发现', icon: Sparkles },
      { page: 'history', label: '记录', icon: History },
    ],
  },
  {
    title: '工坊',
    items: [
      { page: 'routes', label: '线路', icon: Route },
      { page: 'routehub', label: '线路库', icon: Globe },
      { page: 'terrain3d', label: '地形', icon: Mountain },
      { page: 'ai', label: 'AI 助手', icon: Bot },
    ],
  },
]

/** 导航：展开 220px（分组 + 文字），收起 64px（图标轨 + 悬停提示）。底部常驻运行状态卡。 */
export function Rail({ workflowActive = false }: { workflowActive?: boolean } = {}) {
  const { page, setPage, navCollapsed: mini, toggleNav, showTerrain3D, showGathering, showWorkflows } = useUi()
  // 返回原始字符串避免高频快照推送触发无效重渲染
  const activeTaskTag = useEngine((s) => {
    const snap = s.snapshot
    if (eggThiefActive(snap.egg_thief)) {
      return `eggthief:${snap.paused ? 'paused' : 'running'}`
    }
    if (snap.mill_running) {
      return 'mill:running'
    }
    if (snap.running || snap.paused || snap.enabled || snap.preparing) {
      const kind = (snap.task_kind ?? '').toLowerCase()
      const target: Page =
        kind.includes('egg') ? 'eggthief'
          : kind.includes('mill') ? 'mill'
            : kind.includes('farm') || kind.includes('shiny') ? 'farm'
              : kind.includes('gather') ? 'gathering'
                : kind.includes('workflow') ? 'workflows'
                  : 'patrol'
      return `${target}:${snap.paused ? 'paused' : 'running'}`
    }
    return ''
  })
  const [liveTaskPage, liveTaskState] = activeTaskTag ? activeTaskTag.split(':') : ['', '']

  const item = (p: Page, label: string, Icon: Icon, beta?: boolean) => {
    const active = page === p
    const isTaskRunning = (liveTaskPage === p && liveTaskState === 'running') || (p === 'workflows' && workflowActive)
    const isTaskPaused = liveTaskPage === p && liveTaskState === 'paused' && !(p === 'workflows' && workflowActive)
    const button = (
      <button
        key={p}
        onClick={() => setPage(p)}
        onMouseEnter={() => prefetchPage(p)}
        onFocus={() => prefetchPage(p)}
        aria-current={active ? 'page' : undefined}
        aria-label={mini ? (beta ? `${label} (Beta)` : label) : undefined}
        className={cn(
          'relative flex h-9 w-full items-center gap-3 rounded-xl border px-3 text-sm transition-colors outline-none',
          'focus-visible:ring-[3px] focus-visible:ring-ring',
          mini && 'justify-center px-0',
          active
            ? 'border-border/70 bg-card font-medium text-foreground shadow-xs'
            : 'border-transparent text-muted-foreground hover:bg-accent/70 hover:text-foreground',
        )}
      >
        {active && (
          <span
            aria-hidden="true"
            className="ui-rail-indicator pointer-events-none absolute top-1/2 left-0.5 h-4 w-[3px] rounded-full bg-primary"
          />
        )}
        <Icon className={cn('size-[18px] shrink-0', active && 'text-primary')} strokeWidth={active ? 2.2 : 1.8} />
        {!mini && <span className="truncate">{label}</span>}
        {(isTaskRunning || isTaskPaused) && (
          <span
            aria-hidden="true"
            title={isTaskRunning ? '任务运行中' : '任务已暂停'}
            className={cn(
              'shrink-0 rounded-full',
              mini ? 'absolute top-1.5 right-1.5 size-2 ring-2 ring-chrome' : 'ml-auto size-2',
              isTaskRunning ? 'ui-task-dot-running bg-emerald-500' : 'bg-amber-500',
            )}
          />
        )}
        {!mini && beta && !isTaskRunning && !isTaskPaused && (
          <span
            title="测试功能"
            className="ml-auto mt-1 shrink-0 self-start rounded-full border border-muted-foreground/20 bg-muted/50 px-1.5 py-[1px] text-[9px] font-medium leading-tight text-muted-foreground/80"
          >
            Beta
          </span>
        )}
      </button>
    )
    return mini ? (
      <Tip key={p} content={beta ? `${label} · Beta` : label} side="right">
        {button}
      </Tip>
    ) : (
      button
    )
  }

  return (
    <nav
      aria-label="主导航"
      className={cn(
        'flex h-full shrink-0 flex-col bg-chrome pt-1 pb-3 transition-[width] duration-[220ms] ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
        mini ? 'w-16 px-2' : 'w-[220px] px-3',
      )}
    >
      <div className={cn('mb-4 flex h-12 shrink-0 items-center gap-2', mini ? 'justify-center' : 'px-0.5')}>
        {mini ? (
          <Tip content="展开侧栏" side="right">
            <button
              type="button"
              onClick={toggleNav}
              aria-label="展开侧栏"
              aria-expanded={false}
              className="group relative grid size-12 shrink-0 place-items-center rounded-lg outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring"
            >
              <span
                aria-hidden="true"
                className="transition-opacity duration-150 group-hover:opacity-0 group-focus-visible:opacity-0 motion-reduce:transition-none"
              >
                <BrandMark size={44} />
              </span>
              <PanelLeftOpen
                aria-hidden="true"
                strokeWidth={1.8}
                className="absolute size-[18px] text-foreground opacity-0 transition-opacity duration-150 group-hover:opacity-100 group-focus-visible:opacity-100 motion-reduce:transition-none"
              />
            </button>
          </Tip>
        ) : (
          <>
            <BrandMark size={46} className="shrink-0" />
            <div className="min-w-0 flex-1" title={`${PRODUCT_NAME}`}>
              <BrandWordmark showVersion={false} />
            </div>
            <CollapseButton icon={PanelLeftClose} onClick={toggleNav} label="收起侧栏" />
          </>
        )}
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto">
        {GROUPS.map((g) => (
          <div key={g.title} className="flex flex-col gap-0.5">
            {!mini && <div className="px-3 pb-1.5 text-xs text-muted-foreground">{g.title}</div>}
            {mini && g !== GROUPS[0] && <div className="mx-3 mb-2 h-px bg-border" />}
            {g.items
              .filter((n) => {
                if (n.page === 'terrain3d') return showTerrain3D
                if (n.page === 'gathering') return showGathering
                if (n.page === 'workflows') return showWorkflows
                return true
              })
              .map((n) => item(n.page, n.label, n.icon, n.beta))}
          </div>
        ))}
      </div>

      <StatusCard mini={mini} />
      <RailVersion />
    </nav>
  )
}

function CollapseButton({ icon: Icon, onClick, label }: { icon: Icon; onClick: () => void; label: string }) {
  return (
    <Tip content={label} side="right">
      <button
        onClick={onClick}
        aria-label={label}
        className="grid size-8 shrink-0 place-items-center rounded-lg text-muted-foreground transition-colors outline-none hover:bg-accent hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring"
      >
        <Icon className="size-[18px]" strokeWidth={1.8} />
      </button>
    </Tip>
  )
}

/** 侧栏最底部的版本行：展开与收起都水平居中一行小号版本号。 */
function RailVersion() {
  return (
    <div className="mt-2 flex shrink-0 justify-center border-t border-border/60 px-1 pt-2">
      <span className="whitespace-nowrap rounded-md border border-border/60 bg-muted/40 px-2 py-0.5 font-mono text-[10px] text-muted-foreground">
        {PRODUCT_VERSION_SHORT}
      </span>
    </div>
  )
}

/** 底部全局操作栏：去除冗余引擎状态文字，统一收敛启动/暂停/停止 + 日志 + 设置齿轮。 */
function StatusCard({ mini }: { mini: boolean }) {
  return (
    <div
      className={cn(
        'mt-2 flex shrink-0 border-t border-border/60 pt-2.5',
        mini ? 'flex-col items-center gap-1.5' : 'items-center gap-1',
      )}
    >
      <RuntimeTools mini={mini} />
    </div>
  )
}
