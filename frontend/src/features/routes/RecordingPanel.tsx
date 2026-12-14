import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Panel } from '@/components/shell/Panel'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Segmented } from '@/components/ui/segmented'
import { api } from '@/lib/api'
import {
  useConfigItem,
  useHealth,
  useRecording,
  useRecordingCommand,
  useRecordingCompilePreview,
} from '@/lib/queries'
import { recordingAllowed } from '@/lib/recording'
import { confirmAction } from '@/lib/dialogs'
import { isTaskActive, TAKEOFF_MODE_KEY } from '@/lib/patrol-state'
import type { RecordingLocomotion, Route, TakeoffMode } from '@/lib/types'
import { useEngine } from '@/stores/engine'
import { confirmRouteLeave, useRouteDraft } from '@/stores/routeDraft'
import { useUi } from '@/stores/ui'

const ACTION_KINDS: Record<string, string> = {
  horizontal: '平移',
  ascend: '上升',
  descend: '下降',
  takeoff: '起飞',
  takeoff_tap: '起飞轻按',
  space: '空格',
  vertical_unknown: '未辨明升降',
  sprint: '冲刺',
  shift: '冲刺',
  gather: '采集(F)',
}

const LOCO_META: Record<RecordingLocomotion, { label: string; color: string; bg: string; engine: string }> = {
  foot: { label: '角色陆行', color: '#f59e0b', bg: 'bg-amber-500', engine: '方案 D' },
  mount: { label: '坐骑陆行', color: '#22c55e', bg: 'bg-emerald-500', engine: '方案 F' },
  air: { label: '飞行', color: '#38bdf8', bg: 'bg-sky-400', engine: '方案 F' },
}

const PURPOSE_LABELS: Record<'auto' | 'patrol' | 'shiny' | 'farm', string> = {
  auto: '自动',
  patrol: '巡航',
  shiny: '刷闪',
  farm: '刷怪',
}

function backendText(backend?: string): string {
  if (backend === 'direct_d') return '方案 D'
  if (backend === 'phase_f') return '方案 F'
  if (backend === 'sift') return 'SIFT 兜底'
  return '待定位'
}

function ReviewList<T>({ title, items, row }: { title: string; items: T[]; row: (item: T) => ReactNode }) {
  const [open, setOpen] = useState(false)
  const [page, setPage] = useState(0)
  const pages = Math.max(1, Math.ceil(items.length / 12))
  const current = Math.min(page, pages - 1)
  return (
    <details className="mt-2 rounded-lg border border-border/60 bg-muted/20 px-2.5 py-1.5 text-xs" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer select-none font-medium text-muted-foreground hover:text-foreground">
        {title}（{items.length}）
      </summary>
      {open && (
        <div className="mt-1.5">
          {!items.length && <p className="text-muted-foreground">暂无记录。</p>}
          <ol start={current * 12 + 1} className="divide-y divide-border/40">
            {items.slice(current * 12, current * 12 + 12).map((item, i) => (
              <li className="py-1.5" key={current * 12 + i}>{row(item)}</li>
            ))}
          </ol>
          {pages > 1 && (
            <div className="mt-1.5 flex items-center gap-2">
              <Button size="sm" variant="outline" disabled={!current} onClick={() => setPage(current - 1)}>上一页</Button>
              <span className="tabular-nums text-muted-foreground">{current + 1} / {pages}</span>
              <Button size="sm" variant="outline" disabled={current + 1 >= pages} onClick={() => setPage(current + 1)}>下一页</Button>
            </div>
          )}
        </div>
      )}
    </details>
  )
}

export function RecordingPanel({ mid, ready, modeSwitch, adopt }: {
  mid: string; ready: boolean; modeSwitch: ReactNode; adopt: (route: Route, issues: string[]) => void
}) {
  const health = useHealth()
  const allowed = recordingAllowed(health.data)
  const query = useRecording(allowed)
  const state = allowed ? query.data : undefined
  const command = useRecordingCommand()
  const compile = useRecordingCompilePreview(state, mid, ready)
  const { preview, config, payload } = compile

  const [pending, setPending] = useState(false)
  const [showTips, setShowTips] = useState(false)
  const [error, setError] = useState('')
  const [saveNotice, setSaveNotice] = useState('')
  const lock = useRef(false)
  const mounted = useRef(false)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  const queryClient = useQueryClient()
  const savedMode = useConfigItem(TAKEOFF_MODE_KEY)?.value
  const [override, setMode] = useState<TakeoffMode>()
  const mode = override ?? (savedMode === '长按跳跃' || savedMode === '长按空格' ? '长按跳跃' : '连续跳跃')

  const dirty = useRouteDraft(s => s.dirty)
  const leased = useEngine(s => s.snapshot.recording_active === true)
  const activeTask = useEngine(s => isTaskActive(s.snapshot))
  const follow = useUi(s => s.followPlayer)

  const session = state?.session_id ?? null
  const recording = state?.status === 'recording'
  const finishing = recording && state.guide?.phase === 'finishing'
  const stopped = state?.status === 'stopped'
  const sameMap = state?.map_id === mid

  const isActiveView = () =>
    mounted.current && useUi.getState().page === 'routes' && useUi.getState().mapId === mid && useUi.getState().recordingGuide

  const run = async (action: () => Promise<void>) => {
    if (!allowed || lock.current) return
    lock.current = true
    setPending(true)
    setError('')
    try {
      await action()
    } catch (e) {
      if (isActiveView()) setError(e instanceof Error ? e.message : '录制操作失败，请重试。')
    } finally {
      lock.current = false
      if (mounted.current) setPending(false)
    }
  }

  const handleSaveV2 = async (saveMode: 'route' | 'macro' | 'both') => {
    if (!payload || query.isError || !ready || !sameMap || leased || activeTask) return
    setSaveNotice('')
    const res = await api.recordingSaveV2({ ...payload, save_mode: saveMode })
    await queryClient.invalidateQueries({ queryKey: ['routes', mid] })
    const names = res.saved_names?.join('、') || (saveMode === 'both' ? '可回放线路 + 按键宏' : saveMode === 'macro' ? '纯按键宏' : '可回放线路')
    const parts: string[] = [`已保存：${names}`]
    if (res.route_meta?.stats) {
      parts.push(`${res.route_meta.stats.waypoints} 航点`)
    }
    if (res.macro_stats?.events) {
      parts.push(`${res.macro_stats.events} 条宏事件`)
    }
    setSaveNotice(parts.join(' · '))
  }

  const handleAdoptToEditor = async () => {
    if (!preview || query.isError || !ready || !sameMap || leased || activeTask) return
    if (!(await confirmRouteLeave(false)) || !isActiveView()) return
    adopt(structuredClone(preview.route), preview.issues)
  }

  const activeLoco: RecordingLocomotion | null =
    state?.locomotion === 'foot' || state?.locomotion === 'mount' || state?.locomotion === 'air'
      ? state.locomotion
      : null
  const locoCounts = state?.locomotion_counts ?? { foot: 0, mount: 0, air: 0 }
  const totalLoco = Math.max(1, locoCounts.foot + locoCounts.mount + locoCounts.air)

  const resolvedPurpose = preview?.resolved_purpose ?? (config.purpose === 'auto' ? 'patrol' : config.purpose)
  const routeSaveLabel =
    resolvedPurpose === 'shiny' ? '保存为刷闪线路' : resolvedPurpose === 'farm' ? '保存为刷怪线路' : '保存为巡航线路'
  const showCombatConfig =
    resolvedPurpose === 'shiny' || resolvedPurpose === 'farm' || (preview?.combat_zones.length ?? 0) > 0

  const segTotalDur = Math.max(0.1, (preview?.segments ?? []).reduce((acc, s) => acc + Math.max(0.1, s.duration), 0))

  const subtitle = dirty
    ? '编辑草稿已保留 · 未保存'
    : recording
      ? '实时三态自适应定位采集中'
      : stopped
        ? '一次录制 · 双模式编译保存'
        : '巡航 / 刷闪 / 刷怪一体化录制'

  return (
    <Panel
      title="录制工作台"
      subtitle={subtitle}
      actions={modeSwitch}
      headerClassName="px-4 pt-3 pb-2"
      footer={
        <div className="flex flex-wrap items-center gap-2">
          {!recording && !stopped && (
            <Button
              size="sm"
              className="flex-1"
              disabled={!allowed || !ready || activeTask || leased || query.isError || state?.status !== 'idle' || pending}
              onClick={() => void run(async () => {
                setSaveNotice('')
                compile.reset()
                await command.mutateAsync({ action: 'start', mid, mode })
                if (isActiveView()) {
                  setMode(undefined)
                  useUi.getState().setFollowPlayer(true)
                }
              })}
            >
              开始录制
            </Button>
          )}
          {recording && (
            <Button
              size="sm"
              variant="destructive"
              className="flex-1"
              disabled={!allowed || !session || pending || finishing}
              onClick={() => void run(async () => {
                if (session) await command.mutateAsync({ action: 'stop', session })
              })}
            >
              {finishing ? '正在收尾…' : '停止录制 (F8)'}
            </Button>
          )}
          {stopped && sameMap && (
            <>
              <Button
                size="sm"
                className="flex-1"
                disabled={!preview || query.isError || pending || leased || activeTask}
                onClick={() => void run(() => handleSaveV2('route'))}
              >
                {routeSaveLabel}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={!session || query.isError || pending || leased || activeTask}
                onClick={() => void run(() => handleSaveV2('macro'))}
              >
                存为纯按键宏
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={!preview || query.isError || pending || leased || activeTask}
                onClick={() => void run(() => handleSaveV2('both'))}
              >
                两种都存
              </Button>
            </>
          )}
          {session && (
            <Button
              size="sm"
              variant="ghost"
              disabled={!allowed || pending}
              onClick={() => void run(async () => {
                if (await confirmAction('丢弃本次录制的所有采样与按键记录？', { confirmText: '丢弃录制' }) && isActiveView()) {
                  setSaveNotice('')
                  compile.reset()
                  await command.mutateAsync({ action: 'cancel', session })
                }
              })}
            >
              丢弃
            </Button>
          )}
        </div>
      }
    >
      {/* 环境与阻塞提示 */}
      {!allowed && (
        <div role="status" className="mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
          {health.data?.readonly || health.data?.simulate ? '只读或模拟模式下不可录制，不会监听游戏按键。' : '尚未确认运行环境，录制暂不可用。'}
        </div>
      )}
      {!ready && <p className="mb-2 text-xs text-warning">当前地图目录未就绪。</p>}
      {leased && !session && <p className="mb-2 text-xs text-warning">录制会话占用中，请等待状态同步。</p>}
      {activeTask && !session && <p className="mb-2 text-xs text-warning">请先停止当前正在运行的自动任务。</p>}
      {session && !sameMap && (
        <p role="alert" className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-warning">
          此录制属于地图 {state?.map_id}，请切回该地图查看与保存。
        </p>
      )}

      {/* 阶段 1：待录制 */}
      {!recording && !stopped && (
        <div className="space-y-3">
          <div className="rounded-xl border border-border/70 bg-card/60 p-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="inline-block size-2 rounded-full bg-emerald-500" />
                <span className="text-sm font-semibold">准备就绪</span>
              </div>
              <button
                type="button"
                className="rounded-md border border-border/70 px-2 py-0.5 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground"
                onClick={() => setShowTips(v => !v)}
              >
                {showTips ? '收起说明' : '操作说明 ?'}
              </button>
            </div>
            <p className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
              站在出发传送点或 Boss 附近后点「开始录制」，直接切回游戏跑一圈；结束后按 <kbd className="rounded border border-border bg-muted px-1 py-0.5 font-mono text-[10px]">F8</kbd> 停录。
            </p>
            <div className="mt-2.5 flex flex-wrap gap-1.5">
              {(['foot', 'mount', 'air'] as const).map(k => (
                <span key={k} className="inline-flex items-center gap-1.5 rounded-full border border-border/60 bg-background/70 px-2 py-0.5 text-[11px]">
                  <span className={`size-2 rounded-full ${LOCO_META[k].bg}`} />
                  <span>{LOCO_META[k].label}</span>
                  <span className="text-muted-foreground">· {LOCO_META[k].engine}</span>
                </span>
              ))}
            </div>
            {showTips && (
              <ol className="mt-2.5 list-decimal space-y-1 border-t border-border/50 pt-2 pl-4 text-[11px] leading-relaxed text-muted-foreground">
                <li>自动识别角色陆行、坐骑陆行与飞行三种形态，并自动切换对应的定位引擎。</li>
                <li>自动记录移动、起飞升降、采集（F）以及战斗按键（1/2/3/Q/E/R/左键，遵循自定义键位）。</li>
                <li>停录后可编译为标准「可回放线路」（巡航/刷闪/刷怪闭环），也可另存为「纯按键宏」。</li>
              </ol>
            )}
          </div>

          <div className="flex items-center justify-between gap-3 rounded-xl border border-border/60 bg-muted/20 px-3 py-2">
            <div>
              <div className="text-xs font-medium">起飞方式</div>
              <div className="text-[11px] text-muted-foreground">用于识别飞行起飞动作</div>
            </div>
            <Segmented
              aria-label="录制起飞方式"
              value={mode}
              onValueChange={v => setMode(v as TakeoffMode)}
              options={(['连续跳跃', '长按跳跃'] as const).map(value => ({ value, label: value, disabled: pending || !allowed }))}
            />
          </div>
        </div>
      )}

      {/* 阶段 2：录制中 */}
      {recording && state && (
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2">
            <div className="flex items-center gap-2">
              <span className="inline-block size-2.5 animate-pulse rounded-full bg-rose-500" />
              <span className="text-sm font-semibold text-rose-600 dark:text-rose-300">
                {finishing ? '停录收尾中…' : '正在录制'}
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="rounded bg-background/80 px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">F8 停录</span>
              {sameMap && (
                <Button size="sm" variant="outline" className="h-6 px-2 text-[11px]" aria-pressed={follow} onClick={() => useUi.getState().setFollowPlayer(!follow)}>
                  {follow ? '已跟随' : '跟随位置'}
                </Button>
              )}
            </div>
          </div>

          {/* 2×2 实时仪表盘 */}
          <div className="grid grid-cols-2 gap-2">
            <div className="rounded-lg border border-border/60 bg-card/60 px-2.5 py-2">
              <div className="text-[11px] text-muted-foreground">录制时长</div>
              <div className="mt-0.5 text-base font-semibold tabular-nums">{state.elapsed.toFixed(1)}s</div>
            </div>
            <div className="rounded-lg border border-border/60 bg-card/60 px-2.5 py-2">
              <div className="text-[11px] text-muted-foreground">定位点 / 缺口</div>
              <div className="mt-0.5 text-base font-semibold tabular-nums">
                {state.points.length} <span className="text-xs font-normal text-muted-foreground">/ {state.gap_count ?? 0} 缺口</span>
              </div>
            </div>
            <div className="rounded-lg border border-border/60 bg-card/60 px-2.5 py-2">
              <div className="text-[11px] text-muted-foreground">当前形态 · 引擎</div>
              <div className="mt-0.5 flex items-center gap-1.5 text-xs font-semibold">
                <span className={`size-2 rounded-full ${activeLoco ? LOCO_META[activeLoco].bg : 'bg-muted-foreground/50'}`} />
                <span>{activeLoco ? LOCO_META[activeLoco].label : '识别中'}</span>
                <span className="font-normal text-muted-foreground">· {backendText(state.localizer_backend)}</span>
              </div>
            </div>
            <div className="rounded-lg border border-border/60 bg-card/60 px-2.5 py-2">
              <div className="text-[11px] text-muted-foreground">采集 / 战斗</div>
              <div className="mt-0.5 text-xs font-semibold tabular-nums">
                {state.gather_count ?? 0} 采集 <span className="font-normal text-muted-foreground">·</span> {state.combat_count ?? 0} 战斗
              </div>
            </div>
          </div>

          {/* 三态占比条 */}
          <div className="space-y-1">
            <div className="flex h-2 overflow-hidden rounded-full bg-muted">
              {(['foot', 'mount', 'air'] as const).map(k => {
                const pct = (locoCounts[k] / totalLoco) * 100
                if (pct <= 0) return null
                return <div key={k} className={LOCO_META[k].bg} style={{ width: `${pct}%` }} title={`${LOCO_META[k].label} ${locoCounts[k]} 点`} />
              })}
            </div>
            <div className="flex items-center justify-between text-[11px] text-muted-foreground">
              <span>陆行 {locoCounts.foot} · 坐骑 {locoCounts.mount} · 飞行 {locoCounts.air}</span>
              <span>{state.heading === null ? '朝向待定' : `朝向 ${state.heading.toFixed(0)}°`}</span>
            </div>
          </div>

          <p className="rounded-lg bg-accent/60 px-3 py-2 text-xs text-muted-foreground">
            {state.guide?.text || state.stage}
          </p>
        </div>
      )}

      {/* 阶段 3：停录后编译与双模式保存 */}
      {stopped && sameMap && state && (
        <div className="space-y-3">
          {/* 三态时间轴条 */}
          <div className="rounded-xl border border-border/70 bg-card/60 p-3">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold">录制编译摘要</span>
              <span className="tabular-nums text-muted-foreground">
                {preview
                  ? `${preview.stats.raw_points} 点 → ${preview.stats.waypoints} 航点 · ${preview.stats.duration.toFixed(1)}s`
                  : compile.query.isError
                    ? '编译失败'
                    : state.points.length < 2
                      ? '采样点不足'
                      : '正在编译…'}
              </span>
            </div>

            {preview && preview.segments.length > 0 && (
              <div className="mt-2 space-y-1.5">
                <div className="flex h-2.5 overflow-hidden rounded-full bg-muted">
                  {preview.segments.map((seg, idx) => (
                    <div
                      key={idx}
                      className={`${LOCO_META[seg.mode].bg} border-r border-background/40 last:border-r-0`}
                      style={{ width: `${(Math.max(0.1, seg.duration) / segTotalDur) * 100}%` }}
                      title={`${LOCO_META[seg.mode].label} · ${seg.duration.toFixed(1)}s (${seg.count}点)`}
                    />
                  ))}
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
                  {(['foot', 'mount', 'air'] as const).map(k => (
                    <span key={k} className="inline-flex items-center gap-1">
                      <span className={`size-2 rounded-full ${LOCO_META[k].bg}`} />
                      {LOCO_META[k].label}
                    </span>
                  ))}
                  {preview.stats.has_departure_ref && <span className="text-emerald-600 dark:text-emerald-400">· 已绑定出发锚点</span>}
                  {preview.stats.bridged_gaps > 0 && <span className="text-amber-600 dark:text-amber-400">· 桥接 {preview.stats.bridged_gaps} 处缺口</span>}
                  {preview.stats.gather_count > 0 && <span>· {preview.stats.gather_count} 处采集</span>}
                  {preview.stats.combat_zones > 0 && <span className="text-purple-600 dark:text-purple-400">· {preview.stats.combat_zones} 个战斗区</span>}
                </div>
              </div>
            )}

            {compile.query.isError && (
              <div role="alert" className="mt-2 flex items-center justify-between gap-2 text-xs text-destructive">
                <span>{compile.query.error.message}</span>
                <Button size="sm" variant="outline" disabled={pending} onClick={() => void compile.query.refetch()}>重试</Button>
              </div>
            )}
          </div>

          {/* 线路用途 & 名称 & 平滑设置 */}
          <div className="space-y-2.5 rounded-xl border border-border/60 bg-muted/15 p-3">
            <div className="space-y-1">
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium">线路用途</span>
                {config.purpose === 'auto' && preview && (
                  <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[11px] text-primary">
                    识别为：{PURPOSE_LABELS[preview.detected_purpose]}
                  </span>
                )}
              </div>
              <Segmented
                aria-label="录制线路用途"
                value={config.purpose}
                onValueChange={v => compile.configure({ purpose: v as 'auto' | 'patrol' | 'shiny' | 'farm' })}
                options={(['auto', 'patrol', 'shiny', 'farm'] as const).map(value => ({
                  value,
                  label: PURPOSE_LABELS[value],
                  disabled: pending,
                }))}
              />
            </div>

            <div className="space-y-1">
              <label className="text-xs font-medium" htmlFor="recording-route-name">路线名称（可选）</label>
              <Input
                id="recording-route-name"
                value={config.routeName}
                disabled={pending}
                placeholder={preview?.route.name || '留空将自动按类型与时间命名'}
                onChange={e => compile.configure({ routeName: e.target.value })}
              />
            </div>

            <div className="space-y-1">
              <label className="flex items-center justify-between text-xs font-medium" htmlFor="recording-strength">
                <span>平滑与抽稀强度</span>
                <span className="tabular-nums text-muted-foreground">{config.smoothing} / 100</span>
              </label>
              <input
                id="recording-strength"
                type="range"
                className="w-full accent-primary"
                min={0}
                max={100}
                step={1}
                value={config.smoothing}
                disabled={pending}
                onChange={e => compile.configure({ smoothing: e.target.valueAsNumber })}
              />
            </div>

            <div className="flex flex-wrap items-center gap-4 pt-0.5 text-xs">
              <label className="flex cursor-pointer items-center gap-1.5">
                <Checkbox checked={config.trimIdle} onCheckedChange={v => compile.configure({ trimIdle: v === true })} />
                <span>裁剪首尾静止</span>
              </label>
              <label className="flex cursor-pointer items-center gap-1.5">
                <Checkbox checked={config.showRaw} onCheckedChange={v => compile.configure({ showRaw: v === true })} />
                <span>叠加原始轨迹</span>
              </label>
            </div>
          </div>

          {/* 刷闪 / 刷怪战斗围栏配置（自动出现） */}
          {showCombatConfig && (
            <div className="space-y-2.5 rounded-xl border border-purple-500/30 bg-purple-500/5 p-3">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-purple-700 dark:text-purple-300">刷闪 / 刷怪战斗配置</span>
                <span className="text-[11px] text-muted-foreground">电子围栏与循环</span>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <label className="space-y-1 text-xs">
                  <span className="text-muted-foreground">电子围栏半径 (m)</span>
                  <Input
                    inputMode="decimal"
                    value={config.fenceRadiusM}
                    disabled={pending}
                    placeholder={preview?.combat_zones[0] ? `${preview.combat_zones[0].fence_radius_m.toFixed(0)}` : '20'}
                    onChange={e => compile.configure({ fenceRadiusM: e.target.value })}
                  />
                </label>
                <label className="space-y-1 text-xs">
                  <span className="text-muted-foreground">单点驻留时长 (s)</span>
                  <Input
                    inputMode="decimal"
                    value={config.dwellSeconds}
                    disabled={pending}
                    placeholder={preview?.combat_zones[0] ? `${preview.combat_zones[0].dwell_seconds.toFixed(1)}` : '12'}
                    onChange={e => compile.configure({ dwellSeconds: e.target.value })}
                  />
                </label>
              </div>
              <label className="block space-y-1 text-xs">
                <span className="text-muted-foreground">技能循环序列（空格或逗号分隔）</span>
                <Input
                  value={config.actionsText}
                  disabled={pending}
                  placeholder={preview?.rotation_tokens.length ? preview.rotation_tokens.join(' ') : '例如：e q lmb lmb'}
                  onChange={e => compile.configure({ actionsText: e.target.value })}
                />
              </label>
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="text-muted-foreground">循环策略</span>
                <Segmented
                  aria-label="刷怪循环策略"
                  value={config.loopMode}
                  onValueChange={v => compile.configure({ loopMode: v as 'respawn_wait' | 'tp_reset' })}
                  options={[
                    { value: 'respawn_wait', label: '原地等刷新', disabled: pending },
                    { value: 'tp_reset', label: '传回重置', disabled: pending },
                  ]}
                />
              </div>
            </div>
          )}

          {/* 二级操作：进入编辑器微调 */}
          <div className="flex items-center justify-between rounded-lg border border-border/50 bg-muted/15 px-3 py-1.5 text-xs">
            <span className="text-muted-foreground">想手动增删航点或调整高度？</span>
            <Button
              size="sm"
              variant="ghost"
              className="h-auto px-1.5 py-0.5 text-xs text-primary hover:underline"
              disabled={!preview || query.isError || pending || leased || activeTask}
              onClick={() => void run(handleAdoptToEditor)}
            >
              导入编辑器微调 →
            </Button>
          </div>
        </div>
      )}

      {/* 折叠详情与提示 */}
      {session && state && (
        <ReviewList
          key={session}
          title="原始动作时间线"
          items={state.actions}
          row={a => (
            <>
              第 {a.segment} 段 · {a.keys.join('+')} · {ACTION_KINDS[a.kind] ?? a.kind} · {a.confirmed ? '已确认' : '待确认'}
              <br />
              <span className="text-muted-foreground">{a.start.toFixed(2)}–{a.end.toFixed(2)}s（持续 {a.seconds.toFixed(2)}s）</span>
            </>
          )}
        />
      )}
      {!!state?.issues.length && (
        <ReviewList title="录制过程提示" items={state.issues} row={issue => <span className="text-warning">{issue}</span>} />
      )}
      {!!preview?.issues.length && (
        <ReviewList title="编译复核提示" items={preview.issues} row={issue => <span className="text-warning">{issue}</span>} />
      )}
      {saveNotice && (
        <p role="status" className="mt-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
          {saveNotice}
        </p>
      )}
      {(error || (allowed && query.error) || health.error) && (
        <p role="alert" className="mt-3 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {error || query.error?.message || health.error?.message}
        </p>
      )}
    </Panel>
  )
}
