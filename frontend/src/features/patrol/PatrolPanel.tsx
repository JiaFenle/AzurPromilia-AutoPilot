import { patrolVisitProblem, usePatrolStart, usePatrolVisit } from '../workflow/patrolPage'
import { type UseQueryResult, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CircleHelp, MapPin, Pause, Play, RotateCcw, Settings, SlidersHorizontal, Square } from 'lucide-react'
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { cn } from '@/lib/utils'
import { Panel } from '@/components/shell/Panel'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Segmented } from '@/components/ui/segmented'
import { Tip } from '@/components/ui/tooltip'
import { api } from '@/lib/api'
import type { FarmProfile } from '@/lib/types'
import { DEFAULT_FARM_PROFILE, saveRotationPrefs } from '@/features/routes/FarmProfileEditor'
import { RotationEditorModal } from '@/features/routes/RotationEditorModal'
import {
  useConfigItem,
  useConfigPending,
  useMapPending,
  useConfigSchema,
  useConfigSet,
  useEngineCommand,
  useGates,
  useHealth,
  useMaps,
  usePerceptionModels,
  useRecordedFollow,
  useRecordedFollowPending,
  useRoutes,
  useUiPreferences,
  useUiPreferencesSet,
} from '@/lib/queries'
import { useEngine } from '@/stores/engine'
import { useUi } from '@/stores/ui'
import { confirmAllRouteLeave } from '@/stores/routeDraft'
import {
  isTaskActive,
  patrolRecoveryState,
  patrolStartState,
  PATROL_CALIBRATION_KEY,
  resolvePatrolFlightMode,
  runtimePresentation,
  type PatrolFlightMode,
  type PatrolStartContext,
  type PatrolStartWrite,
} from '@/lib/patrol-state'
import { ChildSessionBar, RuntimeEnvControls } from './ChildSessionBar'
import { DetectorModelSwitch } from './DetectorModelSwitch'
import { LiveStatus } from './LiveStatus'
import { LastResult } from './LastResult'
import { MissingResourcesNotice } from '@/features/setup/MissingResourcesNotice'
import { ModeSection, type ModeConversion } from './Preflight'
import { ROUTE_KEY, RouteList } from './RouteList'
import { PatrolScheduleCard } from './PatrolScheduleCard'

/* 巡航页任务面板（DESIGN.md §5.1）。
 * 自上而下就是一次巡航的流程：检查环境 → 选方式 → 选航线 → 开始；
 * 运行中顶部换成实时状态，配置区锁定，底部操作换成暂停/停止。 */
export function PatrolPanel({ purpose = 'patrol' }: { purpose?: 'patrol' | 'farm' }) {
  const schema = useConfigSchema()
  const health = useHealth()
  const mode = runtimePresentation(health.data?.simulate)
  const snapshot = useEngine((s) => s.snapshot)
  const connected = useEngine((s) => s.connected)
  const { mapId } = useUi()
  const mapPending = useMapPending()
  const uiPrefsQuery = useUiPreferences()
  const uiPrefs = uiPrefsQuery.data?.preferences
  const uiPrefsWrite = useUiPreferencesSet()
  const patrolYoloOn = uiPrefs?.patrol_yolo_special_buoy === true
  const showGearNoticeDot = uiPrefs !== undefined && (
    purpose === 'farm'
      ? uiPrefs.seen_farm_yolo_notice === false
      : uiPrefs.seen_profile_v1_default_notice === false
  )
  const handleSettingsPopoverOpenChange = (open: boolean) => {
    if (!open || !showGearNoticeDot || uiPrefsWrite.isPending) return
    if (purpose === 'farm') {
      uiPrefsWrite.mutate({ seen_farm_yolo_notice: true })
    } else {
      uiPrefsWrite.mutate({ seen_profile_v1_default_notice: true })
    }
  }
  const hud = useConfigItem('游戏内巡航HUD')
  const quickScan = useConfigItem('快速扫描刷新')
  const lastQuickScanRef = useRef<boolean | null>(null)
  if (quickScan !== undefined) lastQuickScanRef.current = quickScan.value === true
  const quickScanOn = quickScan !== undefined ? quickScan.value === true : (lastQuickScanRef.current ?? false)
  const routeItem = useConfigItem(ROUTE_KEY)
  const activeMapId = schema.data?.map_id ?? mapId
  const library = useRoutes(activeMapId)
  const storedRoutes = library.data?.route_store?.routes ?? []
  const hudWrite = useConfigSet(), configPending = useConfigPending()
  const readonly = health.data?.readonly !== false || schema.data?.readonly !== false
  const active = isTaskActive(snapshot) || snapshot.recording_active === true
  // 覆盖两次配置写入的间隔与乐观值；失败后仍需显式重试，不提前开放新启动。
  const [conversion, setConversion] = useState<ModeConversion | null>(null)
  const [preparing, setPreparing] = useState(false)
  const followPending = useRecordedFollowPending()
  const flightMode: PatrolFlightMode = resolvePatrolFlightMode(routeItem?.value, storedRoutes)
  const visit = usePatrolVisit()
  const [forceOn, setForceOn] = useState(Boolean(visit?.step.forceRounds))
  const [rounds, setRounds] = useState(String(visit?.step.forceRounds ?? 0))
  const canForce = purpose === 'patrol' && flightMode !== 'recorded_follow' && mode.kind !== 'demo'
  const forcedRounds = canForce && forceOn ? Number(rounds || '1') : undefined
  const locked = active || preparing || followPending
  // 航线圆点和重试按钮共用一次查询。切换航线或结束巡航后重新读取报告。
  const today = useQuery({
    queryKey: ['patrol-retry-today', activeMapId, schema.dataUpdatedAt, library.dataUpdatedAt,
      active ? snapshot.info?.['航线进度'] ?? 'running' : 'idle'],
    queryFn: api.patrolToday,
    // 写入勾选时沿用同一张地图的圆点，重试仍需等待新队列。
    placeholderData: (previous) => previous?.map_id === activeMapId ? previous : undefined,
    enabled: purpose === 'patrol' && mode.kind === 'real' && connected && schema.data?.ready === true &&
      !configPending && !mapPending && !preparing,
    retry: false,
    refetchInterval: 60_000,
  })
  const quickScanDisabled = locked || readonly || configPending || !quickScan
  const conversionProblem = conversion?.converting ? '正在切换为航线巡航，请稍候' : (conversion?.error ?? '')
  // 点开始巡航后自动把面板滑到顶部，露出实时状态卡片。
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const wasActive = useRef(false)
  useEffect(() => {
    if (active && !wasActive.current) {
      // 找到滚动容器（Panel 的内容区），滚到最顶。
      scrollRef.current?.scrollTo({ top: 0, behavior: 'smooth' })
      // Panel 内部滚动容器不是本组件直接持有，兜底向上找最近可滚动祖先。
      requestAnimationFrame(() => {
        const el = scrollRef.current
        let node = el?.parentElement
        while (node) {
          if (node.scrollHeight > node.clientHeight + 8) {
            node.scrollTo({ top: 0, behavior: 'smooth' })
            break
          }
          node = node.parentElement
        }
      })
    }
    wasActive.current = active
  }, [active])

  const qc = useQueryClient()
  const globalPrefsQ = useQuery({
    queryKey: ['shiny-workshop-global-prefs'],
    queryFn: () => api.shinyWorkshopGlobalPrefs(),
    enabled: purpose === 'farm',
    staleTime: 30_000,
  })
  const saveGlobalPrefsMut = useMutation({
    mutationFn: (body: { force_realtime_astar?: boolean; rotation?: Partial<FarmProfile> }) =>
      api.shinyWorkshopSaveGlobalPrefs(body),
    onSuccess: (res) => {
      if (res?.ok && res.prefs) {
        qc.setQueryData(['shiny-workshop-global-prefs'], res)
      }
    },
  })
  const [rotationModalOpen, setRotationModalOpen] = useState(false)
  const globalForceAstar = globalPrefsQ.data?.prefs?.force_realtime_astar !== false
  const globalRotationProfile = useMemo<FarmProfile>(() => {
    const rot = globalPrefsQ.data?.prefs?.rotation ?? {}
    return {
      ...DEFAULT_FARM_PROFILE,
      ...rot,
      purpose: 'shiny',
      actions: [...(rot.actions ?? DEFAULT_FARM_PROFILE.actions)],
      refresh_keys: [...(rot.refresh_keys ?? DEFAULT_FARM_PROFILE.refresh_keys)],
      smart_mash: rot.smart_mash ?? true,
      smart_mash_chars: [...(rot.smart_mash_chars ?? DEFAULT_FARM_PROFILE.smart_mash_chars ?? [1, 2, 3])],
    }
  }, [globalPrefsQ.data])
  const globalSmartChars = globalRotationProfile.smart_mash_chars?.length
    ? globalRotationProfile.smart_mash_chars
    : [1, 2, 3]
  const globalSkillTag = [
    globalRotationProfile.use_q !== false ? 'Q' : '',
    globalRotationProfile.use_e !== false ? 'E' : '',
    globalRotationProfile.use_r !== false ? 'R' : '',
  ].filter(Boolean).join('/') || '纯平A/重击'
  const globalRotationSummary = globalRotationProfile.smart_mash
    ? `智能滚键盘 · ${globalSmartChars.length === 1 ? `${globalSmartChars[0]}号单人` : `${globalSmartChars.join('/')}轮切`} · ${globalSkillTag}`
    : `普通排轴 · ${globalRotationProfile.actions.length} 步 · ${globalSkillTag}`

  const settings = (
    <>
      {purpose === 'farm' && (
        <Tip content={`全局战斗排轴：${globalRotationSummary}（对所有刷闪线路生效）`} side="top">
          <Button
            type="button"
            size="lg"
            variant="outline"
            aria-label="全局战斗排轴"
            disabled={locked || readonly || saveGlobalPrefsMut.isPending}
            onClick={() => setRotationModalOpen(true)}
            className="size-11 shrink-0 px-0"
          >
            <SlidersHorizontal />
          </Button>
        </Tip>
      )}
      <Popover defaultOpen={visit?.settings === true} onOpenChange={handleSettingsPopoverOpenChange}>
        <PopoverTrigger asChild>
          <Button
            size="lg"
            variant="outline"
            aria-label={purpose === 'farm' ? '刷闪设置' : '巡航设置'}
            className="relative size-11 shrink-0 px-0"
          >
            <Settings />
            {showGearNoticeDot && (
              <span
                aria-hidden
                title={purpose === 'farm' ? '刷闪特殊奇波增强（YOLO）默认开启，有一定开销，点开可按需调整' : '默认识别模型已更新为轻量精准（默认推荐），点开可查看或按需切换'}
                className="pointer-events-none absolute -right-0.5 -top-0.5 size-2.5 rounded-full bg-rose-500 ring-2 ring-background"
              />
            )}
          </Button>
        </PopoverTrigger>
        <PopoverContent side="top" align="end" className="max-h-[70vh] w-[min(92vw,380px)] overflow-y-auto p-3.5">
          <div className="flex min-w-0 flex-col divide-y divide-border/50 [&>*]:py-3 [&>*:first-child]:pt-0 [&>*:last-child]:pb-0">
            {purpose === 'farm' ? (
              <FarmSettingsControls
                locked={locked || readonly}
                forceRealtimeAstar={globalForceAstar}
                forceRealtimeAstarPending={saveGlobalPrefsMut.isPending}
                onToggleForceRealtimeAstar={(next) => saveGlobalPrefsMut.mutate({ force_realtime_astar: next })}
              />
            ) : (
            <>
              <div className="min-w-0 space-y-2.5">
                <DetectorModelSwitch locked={locked} />
                <section aria-label="巡航特殊奇波增强" className="rounded-xl border border-border/60 bg-muted/25 px-3 py-2.5">
                  <div className="flex items-center justify-between gap-3">
                    <span className="flex min-w-0 items-center gap-1.5">
                      <span className="whitespace-nowrap text-xs font-medium text-foreground">巡航特殊奇波增强</span>
                      <Tip content="独立 YOLO 后台异步兜底（仅增强巡航 3D 特殊奇波浮标），不影响上方 4 档通用基础模型" side="top">
                        <CircleHelp className="size-3.5 shrink-0 text-muted-foreground" />
                      </Tip>
                    </span>
                    <Segmented
                      compact
                      aria-label="巡航特殊奇波增强"
                      className="w-28 shrink-0 [&_button]:whitespace-nowrap"
                      value={patrolYoloOn ? 'on' : 'off'}
                      options={[
                        { value: 'off', label: '关', disabled: locked || readonly || uiPrefsWrite.isPending },
                        { value: 'on', label: '开', disabled: locked || readonly || uiPrefsWrite.isPending },
                      ]}
                      onValueChange={(next) => uiPrefsWrite.mutate({ patrol_yolo_special_buoy: next === 'on' })}
                    />
                  </div>
                  <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
                    独立 YOLO 后台异步兜底（仅增强巡航 3D 特殊奇波浮标），默认关闭；开启会增加一定 CPU 开销，紫光杂色重或高配电脑可按需开启。
                  </p>
                </section>
                {schema.data?.ready && (
                  <ModeSection locked={locked} conversion={conversion} onConversionChange={setConversion} />
                )}
              </div>
              <div className="min-w-0">
                <section aria-label="快扫" className="flex items-center justify-between gap-3">
                  <p className="whitespace-nowrap text-xs font-medium text-foreground">快扫</p>
                  <Segmented
                    compact
                    aria-label="快扫模式"
                    className="w-32 shrink-0 [&_button]:whitespace-nowrap"
                    value={quickScanOn ? 'on' : 'off'}
                    options={[
                      { value: 'off', label: '关', disabled: quickScanDisabled, hint: '标准 50m 走廊' },
                      { value: 'on', label: '开', disabled: quickScanDisabled, hint: '78m 宽走廊 + 1/2/3 轮切刷新' },
                    ]}
                    onValueChange={(next) => hudWrite.mutate({ key: '快速扫描刷新', value: next === 'on' })}
                  />
                </section>
                <p className="mt-1 text-right text-[11px] text-muted-foreground">
                  {quickScanOn ? '当前显示：78m 快扫航线（旧 50m 已隐藏）' : '当前显示：50m 标准航线（78m 快扫已隐藏）'}
                </p>
              </div>
            </>
          )}
          <PatrolLoopControl locked={locked || readonly} force={canForce ? {
            enabled: forceOn, toggle: setForceOn, rounds, setRounds,
          } : undefined} />
          <div className="min-w-0">
            <div className="flex items-center justify-between gap-3">
              <span className="flex min-w-0 items-center gap-1.5">
                <span className="whitespace-nowrap text-xs font-medium text-foreground">游戏内巡航 HUD</span>
                <Tip content="运行时在游戏画面叠加状态提示" side="top">
                  <CircleHelp className="size-3.5 shrink-0 text-muted-foreground" />
                </Tip>
              </span>
              <Segmented
                compact
                aria-label="巡航HUD"
                className="w-32 shrink-0 [&_button]:whitespace-nowrap"
                value={hud?.value === false ? 'off' : 'on'}
                options={[
                  { value: 'off', label: '关', disabled: locked || readonly || configPending || !hud },
                  { value: 'on', label: '开', disabled: locked || readonly || configPending || !hud },
                ]}
                onValueChange={(next) => hudWrite.mutate({ key: '游戏内巡航HUD', value: next === 'on' })}
              />
            </div>
            {hudWrite.error && <p role="alert" className="mt-1.5 text-xs text-destructive">{hudWrite.error.message}</p>}
          </div>
          <div className="min-w-0">
            <PatrolScheduleCard readonly={readonly} />
          </div>
        </div>
      </PopoverContent>
    </Popover>
    </>
  )

  return (
    <>
      <Panel
        showCollapse={false}
        footer={
          <ActionBar today={today} forcedRounds={forcedRounds} conversionProblem={conversionProblem} preparing={preparing} followPending={followPending}
            flightMode={flightMode} onPreparingChange={setPreparing} settings={settings} />
        }
      >
      <div ref={scrollRef} className="min-w-0 max-w-full pt-4" data-patrol-panel-content>
        <RuntimeEnvControls />
        <ChildSessionBar locked={locked} />
        <LastResult />
        {!active && mode.kind === 'real' && typeof snapshot.info?.['跟飞前台交接'] === 'string' &&
          !snapshot.info['跟飞前台交接'].startsWith('已确认') &&
          <p role="status" className="mb-3 rounded-lg border border-warning/25 px-3 py-2 text-xs">{snapshot.info['跟飞前台交接']}</p>}
        {mode.kind !== 'real' && (
          <div role="note" className="mb-5 rounded-xl border border-warning/25 bg-warning/[0.06] px-3.5 py-2.5 text-xs">
            <p className="font-medium text-warning">{mode.title}</p>
            <p className="mt-0.5 leading-relaxed text-muted-foreground">{mode.hint}</p>
          </div>
        )}
        {!schema.data?.ready ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            {schema.error?.message ?? schema.data?.hint ?? '加载任务配置…'}
          </p>
        ) : (
          <>
            <MissingResourcesNotice />
            {active && <LiveStatus />}
            <RouteList
              purpose={purpose}
              todayStatus={today.isSuccess && today.data.map_id === activeMapId ? today.data.route_status : undefined}
              locked={locked || conversion?.converting === true}
              topSlot={<PatrolMapDropdown locked={locked || readonly} />}
            />
          </>
        )}
      </div>
    </Panel>
    {purpose === 'farm' && rotationModalOpen && (
      <RotationEditorModal
        open={rotationModalOpen}
        profile={globalRotationProfile}
        onClose={() => setRotationModalOpen(false)}
        onApply={(next) => {
          saveRotationPrefs(next)
          saveGlobalPrefsMut.mutate({ rotation: next })
        }}
      />
    )}
    </>
  )
}

function FarmSettingsControls({
  locked,
  forceRealtimeAstar,
  forceRealtimeAstarPending,
  onToggleForceRealtimeAstar,
}: {
  locked: boolean
  forceRealtimeAstar: boolean
  forceRealtimeAstarPending: boolean
  onToggleForceRealtimeAstar: (next: boolean) => void
}) {
  const shinyStopItem = useConfigItem('刷闪遇闪停机起飞')
  const shinyActionItem = useConfigItem('刷闪遇闪动作')
  const shinyLevelItem = useConfigItem('刷闪浮标识别档位')
  const shinyOcrGateItem = useConfigItem('刷闪OCR距离复核')
  const farmLoopItem = useConfigItem('刷怪多线循环')
  const farmCooldownItem = useConfigItem('刷怪刷新冷却(分钟)')
  const write = useConfigSet()
  const configPending = useConfigPending()
  const farmUiPrefs = useUiPreferences().data?.preferences
  const farmUiPrefsWrite = useUiPreferencesSet()
  const farmYoloOn = farmUiPrefs?.farm_yolo_special_buoy !== false

  const shinyAction: 'off' | 'avoid_route' | 'stop_all' = (() => {
    const raw = String(shinyActionItem?.value ?? '').trim().toLowerCase()
    if (shinyStopItem?.value === false) return 'off'
    if (raw === 'off' || raw === 'avoid_route' || raw === 'stop_all') return raw
    return 'avoid_route'
  })()
  const shinyStopOn = shinyAction !== 'off'
  const shinyOcrGate: 'off' | 'soft' | 'strict' = (() => {
    const raw = String(shinyOcrGateItem?.value ?? 'soft').trim().toLowerCase()
    return raw === 'off' || raw === 'strict' ? raw : 'soft'
  })()
  const shinyLevel: number = (() => {
    const raw = shinyLevelItem?.value
    if (typeof raw === 'number' && Number.isFinite(raw)) {
      return Math.max(1, Math.min(6, Math.round(raw)))
    }
    const text = String(raw ?? '2').trim().toLowerCase()
    if (text === 'low') return 1
    if (text === 'medium' || text === 'strict') return 2
    if (text === 'high' || text === 'ultra') return 3
    const parsed = Number.parseInt(text, 10)
    return Number.isFinite(parsed) ? Math.max(1, Math.min(6, parsed)) : 2
  })()
  const shinyLevelNames: Record<number, string> = {
    1: '宽松',
    2: '标准',
    3: '严格',
    4: '较严',
    5: '极严',
    6: '最高',
  }
  const farmLoopOn = farmLoopItem?.value === true
  const farmCooldownMin = Number(farmCooldownItem?.value ?? 10) || 10
  const [cooldownVal, setCooldownVal] = useState(String(farmCooldownMin))

  useEffect(() => {
    setCooldownVal(String(farmCooldownMin))
  }, [farmCooldownMin])

  const commitCooldown = (raw: string) => {
    const parsed = Math.max(0, Math.min(120, Number.parseInt(raw, 10) || 0))
    setCooldownVal(String(parsed))
    if (parsed !== farmCooldownMin && !locked && !configPending && farmCooldownItem) {
      write.mutate({ key: '刷怪刷新冷却(分钟)', value: parsed })
    }
  }

  return (
    <>
      <div className="min-w-0">
        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <span className="flex min-w-0 items-center gap-1.5">
              <span className="whitespace-nowrap text-xs font-medium text-foreground">遇特殊奇波动作</span>
              <Tip content="仅回避本线：多线自动切往其余未遇闪线路，单线/末线自动回起点停机；关闭：纯刷怪跳过遇闪检测" side="top">
                <CircleHelp className="size-3.5 shrink-0 text-muted-foreground" />
              </Tip>
            </span>
          </div>
          <Segmented
            compact
            aria-label="遇特殊奇波动作"
            className="w-full [&_button]:min-w-0 [&_button]:flex-1 [&_button]:whitespace-nowrap"
            value={shinyAction}
            options={[
              { value: 'off', label: '关闭', disabled: locked || configPending },
              { value: 'avoid_route', label: '仅回避本线', disabled: locked || configPending },
              { value: 'stop_all', label: '停全部任务', disabled: locked || configPending },
            ]}
            onValueChange={(next) => {
              if (locked || configPending) return
              write.mutate({ key: '刷闪遇闪动作', value: next })
              write.mutate({ key: '刷闪遇闪停机起飞', value: next !== 'off' })
            }}
          />
        </div>
        {shinyStopOn && (
          <div className="mt-2.5 space-y-2">
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className="whitespace-nowrap text-xs font-medium text-foreground">3D 浮标识别档位</span>
                  <Tip content="1 档最宽松（3 帧）→ 6 档最严格（8 帧防误报），默认 2 档" side="top">
                    <CircleHelp className="size-3.5 shrink-0 text-muted-foreground" />
                  </Tip>
                </span>
                <span className="whitespace-nowrap text-[11px] font-medium tabular-nums text-muted-foreground">
                  {shinyLevel} 档 · {shinyLevelNames[shinyLevel] ?? '标准'}
                </span>
              </div>
              <Segmented
                compact
                aria-label="3D 浮标识别档位"
                className="w-full [&_button]:min-w-0 [&_button]:flex-1 [&_button]:px-0 [&_button]:tabular-nums"
                value={String(shinyLevel)}
                options={[1, 2, 3, 4, 5, 6].map((lv) => ({
                  value: String(lv),
                  label: String(lv),
                  disabled: locked || configPending || !shinyLevelItem,
                }))}
                onValueChange={(v) => {
                  if (locked || configPending || !shinyLevelItem) return
                  const parsed = Number.parseInt(v, 10)
                  const next = Number.isFinite(parsed) ? Math.max(1, Math.min(6, parsed)) : 2
                  write.mutate({ key: '刷闪浮标识别档位', value: next })
                }}
              />
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className="whitespace-nowrap text-xs font-medium text-foreground">浮标局部 OCR 距离复核</span>
                  <Tip content="复用巡航浮标正下方局部 OCR（~30ms）：软复核首次未读到距离延长一轮不漏真闪；双通道互证或 YOLO 命中免拦截" side="top">
                    <CircleHelp className="size-3.5 shrink-0 text-muted-foreground" />
                  </Tip>
                </span>
              </div>
              <Segmented
                compact
                aria-label="浮标局部 OCR 距离复核"
                className="w-full [&_button]:min-w-0 [&_button]:flex-1 [&_button]:whitespace-nowrap"
                value={shinyOcrGate}
                options={[
                  { value: 'off', label: '关闭', disabled: locked || configPending },
                  { value: 'soft', label: '软复核', disabled: locked || configPending },
                  { value: 'strict', label: '严格', disabled: locked || configPending },
                ]}
                onValueChange={(next) => write.mutate({ key: '刷闪OCR距离复核', value: next })}
              />
            </div>

            <div className="rounded-xl border border-border/60 bg-muted/25 px-3 py-2.5">
              <div className="flex items-center justify-between gap-3">
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className="whitespace-nowrap text-xs font-medium text-foreground">刷闪特殊奇波增强</span>
                  <Tip content="独立 YOLO 后台异步兜底（仅增强刷闪 3D 特殊奇波浮标），与巡航页基础识别模型独立" side="top">
                    <CircleHelp className="size-3.5 shrink-0 text-muted-foreground" />
                  </Tip>
                </span>
                <Segmented
                  compact
                  aria-label="刷闪特殊奇波增强"
                  className="w-28 shrink-0 [&_button]:whitespace-nowrap"
                  value={farmYoloOn ? 'on' : 'off'}
                  options={[
                    { value: 'off', label: '关', disabled: locked || farmUiPrefsWrite.isPending },
                    { value: 'on', label: '开', disabled: locked || farmUiPrefsWrite.isPending },
                  ]}
                  onValueChange={(next) => farmUiPrefsWrite.mutate({ farm_yolo_special_buoy: next === 'on' })}
                />
              </div>
              <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
                独立 YOLO 后台异步兜底（仅增强刷闪 3D 特殊奇波浮标），默认开启；基础识别模型（老 CNN / 新-int8 / 新-fp32）请在巡航页齿轮切换（巡航与刷闪通用，小地图双通道自动跟随热切换）。
              </p>
            </div>
          </div>
        )}
      </div>

      <div className="min-w-0">
        <div className="flex items-center justify-between gap-3">
          <span className="flex min-w-0 items-center gap-1.5">
            <span className="whitespace-nowrap text-xs font-medium text-foreground">跨线循环刷闪</span>
            <Tip content="跑完本轮勾选线路后按刷新周期自动重开（TP1 → TP2 → …）" side="top">
              <CircleHelp className="size-3.5 shrink-0 text-muted-foreground" />
            </Tip>
          </span>
          <Segmented
            compact
            aria-label="跨线循环刷闪"
            className="w-32 shrink-0 [&_button]:whitespace-nowrap"
            value={farmLoopOn ? 'on' : 'off'}
            options={[
              { value: 'off', label: '关', disabled: locked || configPending || !farmLoopItem },
              { value: 'on', label: '开', disabled: locked || configPending || !farmLoopItem },
            ]}
            onValueChange={(next) => write.mutate({ key: '刷怪多线循环', value: next === 'on' })}
          />
        </div>
        {farmLoopOn && (
          <div className="mt-2.5 flex items-center justify-between gap-3">
            <span className="whitespace-nowrap text-xs font-medium text-foreground">每轮奇波刷新冷却</span>
            <div className="relative flex items-center">
              <input
                type="number"
                min={0}
                max={120}
                step={1}
                aria-label="每轮刷新冷却分钟"
                disabled={locked || configPending || !farmCooldownItem}
                value={cooldownVal}
                onChange={(e) => setCooldownVal(e.target.value)}
                onBlur={() => commitCooldown(cooldownVal)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') commitCooldown(cooldownVal)
                }}
                className="h-7 w-20 rounded-md border border-border bg-background pr-7 pl-2 text-right font-mono text-xs outline-none focus:border-primary disabled:opacity-50"
              />
              <span className="pointer-events-none absolute right-2 text-[11px] text-muted-foreground">分</span>
            </div>
          </div>
        )}
        {write.error && <p role="alert" className="mt-1.5 text-[11px] text-destructive">{write.error.message}</p>}
      </div>

      <div className="min-w-0">
        <div className="flex items-center justify-between gap-3">
          <span className="flex min-w-0 items-center gap-1.5">
            <span className="whitespace-nowrap text-xs font-medium text-foreground">强制实时 A* 寻路</span>
            <Tip content="运行时强制所有刷闪线路的所有途经节点启用实时 A* 绕障；关闭后按各线路单节点勾选执行" side="top">
              <CircleHelp className="size-3.5 shrink-0 text-muted-foreground" />
            </Tip>
          </span>
          <Segmented
            compact
            aria-label="强制实时 A* 寻路"
            className="w-32 shrink-0 [&_button]:whitespace-nowrap"
            value={forceRealtimeAstar ? 'on' : 'off'}
            options={[
              { value: 'off', label: '关', disabled: locked || forceRealtimeAstarPending },
              { value: 'on', label: '开', disabled: locked || forceRealtimeAstarPending },
            ]}
            onValueChange={(next) => onToggleForceRealtimeAstar(next === 'on')}
          />
        </div>
      </div>
    </>
  )
}

function PatrolLoopControl({ locked, force }: {
  locked: boolean
  force?: { enabled: boolean; toggle: (v: boolean) => void; rounds: string; setRounds: (v: string) => void }
}) {
  const loopItem = useConfigItem('巡航循环次数')
  const shutdownItem = useConfigItem('循环完成后自动关机')
  const write = useConfigSet()
  const configPending = useConfigPending()
  const current = typeof loopItem?.value === 'number' && Number.isInteger(loopItem.value) ? loopItem.value : 1
  const mode: 'once' | 'infinite' | 'custom' = current === 0 ? 'infinite' : current === 1 ? 'once' : 'custom'
  const [customVal, setCustomVal] = useState(current > 1 ? String(current) : '3')
  const autoShutdown = shutdownItem?.value === true

  useEffect(() => {
    if (current > 1) setCustomVal(String(current))
  }, [current])

  const activeLoop = useEngine((s) => s.snapshot.patrol_loop)
  const forced = !!force && (force.enabled || !!activeLoop)
  const infinite = forced ? (activeLoop?.total ?? Number(force?.rounds || '1')) === 0 : mode === 'infinite'
  const disabled = locked || configPending || !loopItem || forced
  const commit = (next: number) => {
    const clamped = Math.max(0, Math.min(999, Math.trunc(next)))
    if (clamped === current || disabled) return
    write.mutate({ key: '巡航循环次数', value: clamped })
  }

  return (
    <div className="min-w-0">
      {force && (
        <div className="mb-2.5 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium">巡航循环</span>
            <Button size="sm" variant={forced ? 'default' : 'outline'} aria-pressed={forced}
              disabled={locked || configPending} onClick={() => force.toggle(!forced)}>
              强制自动循环{forced ? ' · 已开启' : ''}
            </Button>
          </div>
          {forced && <>
            <label className="flex items-center justify-between text-xs">
              强制循环轮数（0 为无限）
              <input type="number" aria-label="强制循环轮数" min={0} max={999} disabled={locked}
                className="h-7 w-20 rounded-md border border-border bg-background px-2 text-right font-mono"
                value={activeLoop?.total ?? force.rounds}
                onChange={e => {
                  const v = e.target.value
                  if (/^\d{0,3}$/.test(v)) force.setRounds(v === '' ? '' : String(Number(v)))
                }}
                onBlur={() => force.setRounds(force.rounds || '1')} />
            </label>
            <p className="text-[11px] text-muted-foreground">每轮结束或报错后等 5 秒从头开始，失败也计一轮。停止或急停可取消。</p>
          </>}
        </div>
      )}
      <div className="flex items-center justify-between gap-3">
        <span className="whitespace-nowrap text-xs font-medium text-foreground">{force ? '常规模式' : '巡航循环'}</span>
        <Segmented
          compact
          aria-label="巡航循环模式"
          className="w-52 shrink-0 [&_button]:whitespace-nowrap"
          value={mode}
          options={[
            { value: 'once', label: '单轮', disabled },
            { value: 'infinite', label: '无限循环', disabled },
            { value: 'custom', label: '指定轮数', disabled },
          ]}
          onValueChange={(next) => {
            if (next === 'once') commit(1)
            else if (next === 'infinite') commit(0)
            else commit(Math.max(2, Number.parseInt(customVal, 10) || 3))
          }}
        />
      </div>
      {!forced && mode === 'custom' && (
        <div className="mt-2.5 flex items-center justify-between gap-3">
          <span className="whitespace-nowrap text-xs font-medium text-foreground">连续执行轮数（含跨图往返）</span>
          <div className="relative flex items-center">
            <input
              type="number"
              min={2}
              max={999}
              aria-label="指定循环轮数"
              disabled={disabled}
              value={customVal}
              onChange={(e) => setCustomVal(e.target.value)}
              onBlur={() => {
                const parsed = Number.parseInt(customVal, 10)
                if (Number.isFinite(parsed) && parsed >= 2) commit(parsed)
                else setCustomVal(String(Math.max(2, current)))
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  const parsed = Number.parseInt(customVal, 10)
                  if (Number.isFinite(parsed) && parsed >= 2) commit(parsed)
                }
              }}
              className="h-7 w-20 rounded-md border border-border bg-background pr-6 pl-2 text-right font-mono text-xs outline-none focus:border-primary disabled:opacity-50"
            />
            <span className="pointer-events-none absolute right-2 text-[11px] text-muted-foreground">轮</span>
          </div>
        </div>
      )}
      {infinite ? (
        <p className="mt-1.5 text-[11px] text-muted-foreground">
          无限循环期间不会自动关机。点击停止或使用急停热键可结束循环。
        </p>
      ) : (
        <label className="mt-2.5 flex cursor-pointer items-center justify-between gap-3">
          <span>
            <span className="block text-xs font-medium text-foreground">巡航结束后自动关机</span>
            <span className="text-[11px] text-muted-foreground">{forced ? '最后一轮结束后倒计时 30 秒，失败也计一轮。' : '正常结束或因报错提前终止时，倒计时 30 秒。'}停止或急停可取消。</span>
          </span>
          <Checkbox
            aria-label="循环完成后自动关机"
            checked={autoShutdown}
            disabled={locked || configPending || !shutdownItem}
            onCheckedChange={(v) => write.mutate({ key: '循环完成后自动关机', value: v === true })}
          />
        </label>
      )}
      {write.error && <p role="alert" className="mt-1.5 text-[11px] text-destructive">{write.error.message}</p>}
    </div>
  )
}

function PatrolMapDropdown({ locked }: { locked: boolean }) {
  const { mapId } = useUi()
  const maps = useMaps()
  const schema = useConfigSchema()
  const write = useConfigSet()
  const preferences = useUiPreferencesSet()
  const health = useHealth()
  const configPending = useConfigPending()
  const mapPending = useMapPending()
  const [open, setOpen] = useState(false)
  const boxRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('mousedown', onDown)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('mousedown', onDown)
      window.removeEventListener('keydown', onKey)
    }
  }, [open])

  const activeMapId = schema.data?.map_id ?? mapId
  const selections = schema.data?.map_route_selections ?? {}
  const mapOrder = ['sprout_valley', 'felis']
  const sortedMaps = [...(maps.data ?? [])].sort((a, b) => {
    const ai = mapOrder.indexOf(a.id)
    const bi = mapOrder.indexOf(b.id)
    if (ai !== -1 || bi !== -1) return (ai === -1 ? 99 : ai) - (bi === -1 ? 99 : bi)
    return a.name.localeCompare(b.name, 'zh-CN')
  })
  const disabled = locked || configPending || mapPending || preferences.isPending || sortedMaps.length === 0

  const selectMap = async (mid: string) => {
    setOpen(false)
    if (mid === activeMapId || disabled) return
    const target = sortedMaps.find((m) => m.id === mid)
    if (!target || !(await confirmAllRouteLeave(false))) return
    useUi.setState({ mapTouched: true })
    try {
      await write.mutateAsync({ key: '地图', value: target.name })
      if (health.data) await preferences.mutateAsync({ last_map_id: mid })
    } catch {
      /* 错误由下方提示呈现 */
    }
  }

  return (
    <div ref={boxRef} className="space-y-1">
      <div role="tablist" aria-label="切换巡航地图" className="grid auto-cols-fr grid-flow-col gap-1.5">
        {sortedMaps.map((m) => {
          const cnt = selections[m.id]?.length ?? 0
          const isCur = m.id === activeMapId
          return (
            <button
              key={m.id}
              type="button"
              role="tab"
              aria-selected={isCur}
              disabled={disabled}
              onClick={() => void selectMap(m.id)}
              className={cn(
                'flex min-w-0 cursor-pointer items-center justify-between gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs transition-all disabled:cursor-not-allowed disabled:opacity-50',
                isCur
                  ? 'border-primary/45 bg-primary/10 font-medium text-foreground shadow-xs'
                  : 'border-border/60 bg-muted/25 text-muted-foreground hover:bg-muted/50 hover:text-foreground',
              )}
            >
              <span className="flex min-w-0 items-center gap-1.5">
                <MapPin className={cn('size-3.5 shrink-0', isCur ? 'text-primary' : 'text-muted-foreground')} />
                <span className="truncate">{m.name}</span>
              </span>
              <span
                className={cn(
                  'shrink-0 rounded-full px-1.5 py-px text-[10px] font-medium tabular-nums',
                  cnt > 0 ? 'bg-primary/15 text-primary' : 'bg-muted/80 text-muted-foreground',
                )}
              >
                已选 {cnt}
              </span>
            </button>
          )
        })}
      </div>
      {(write.error || preferences.error) && (
        <p role="alert" className="mt-1 text-xs text-destructive">
          切图失败：{write.error?.message ?? preferences.error?.message}
        </p>
      )}
    </div>
  )
}

const RECOVERY_FOCUS_HINT = '3 秒后自动切回游戏；倒计时内可停止。系统拒绝切窗时不会传送。'

function startNoticeScope(token: string, recovery?: ReturnType<typeof patrolRecoveryState>) {
  return recovery ? JSON.stringify([token, recovery.key, recovery.problem]) : token
}

function ActionBar({
  today,
  forcedRounds,
  conversionProblem,
  preparing,
  followPending,
  flightMode,
  onPreparingChange,
  settings,
}: {
  today: UseQueryResult<Awaited<ReturnType<typeof api.patrolToday>>>
  forcedRounds?: number
  conversionProblem: string
  preparing: boolean
  followPending: boolean
  flightMode: PatrolFlightMode
  onPreparingChange: (value: boolean) => void
  settings: ReactNode
}) {
  const { snapshot, connected } = useEngine()
  const qc = useQueryClient()
  const cmd = useEngineCommand()
  const launchFollow = useRecordedFollow()
  const set = useConfigSet()
  const health = useHealth()
  const schema = useConfigSchema()
  const configPending = useConfigPending()
  const mapPending = useMapPending()
  const gates = useGates()
  const perceptionModels = usePerceptionModels()
  const { mapId } = useUi()
  const maps = useMaps()
  const routes = useRoutes(mapId)
  const following = flightMode === 'recorded_follow'
  const inFlight = useRef(false)
  const mounted = useRef(true)
  const [startNotice, setStartNotice] = useState<{
    scope: string; recovery: boolean; kind: 'failure' | 'cancelled'; message: string
  } | null>(null)
  const [sessionOnly, setSessionOnly] = useState(false)
  const context: PatrolStartContext = {
    snapshot,
    connected,
    mapId,
    page: useUi.getState().page,
    flightMode,
    schema,
    health,
    maps,
    routes,
    gates,
    perceptionModels,
    configPending,
    mapPending,
    commandPending: cmd.isPending || followPending,
    conversionProblem,
  }
  const latest = useRef(context)
  latest.current = context
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const state = patrolStartState(context)
  const recoveryState = patrolRecoveryState(context, state.mode.kind)
  const recovery = recoveryState.recovery
  const recoveryRoute = recovery && routes.data?.route_store?.routes.find((route) => route.id === recovery.route_id)
  const busy = cmd.isPending || !connected

  // QueryClient/store 同步读取可覆盖通知尚未触发 React 重渲染的窗口；不另发 REST。
  const readCurrent = useCallback((): PatrolStartContext => {
    const current = latest.current
    const query = <T,>(key: readonly unknown[], fallback: { data?: T; isPending?: boolean; error?: Error | null }) => {
      const cached = qc.getQueryState<T>(key)
      return cached ? { data: cached.data, isPending: cached.status === 'pending', error: cached.error } : fallback
    }
    const engine = useEngine.getState()
    const currentMapId = useUi.getState().mapId
    const currentSchema = query(['config'], current.schema)
    const currentRoutes = query(['routes', currentMapId], currentMapId === current.mapId ? current.routes : { isPending: true })
    const selectedIds = currentSchema.data?.categories?.flatMap((c) => c.items).find((it) => it.key === ROUTE_KEY)?.value
    const resolvedMode = resolvePatrolFlightMode(selectedIds, currentRoutes.data?.route_store?.routes ?? [])
    return {
      ...current,
      snapshot: engine.snapshot,
      connected: engine.connected,
      mapId: currentMapId,
      page: useUi.getState().page,
      flightMode: resolvedMode,
      schema: currentSchema,
      health: query(['health'], current.health),
      maps: query(['maps'], current.maps),
      routes: currentRoutes,
      gates: query(['gates'], current.gates),
      perceptionModels: query(['perception-models'], current.perceptionModels ?? { isPending: true }),
      configPending: qc.isMutating({ mutationKey: ['config-write'] }) > 0,
      mapPending: qc.isMutating({ mutationKey: ['map-management'] }) > 0,
      commandPending: qc.isMutating({ mutationKey: ['engine-command'] }) > 0 || current.commandPending,
    }
  }, [qc])
  const noticeMatches = startNotice !== null &&
    startNotice.scope === startNoticeScope(state.token, startNotice.recovery ? recoveryState : undefined)
  // 即使用户切走又切回（或通知批处理合并了两次变化），也不要恢复旧尝试的失败。
  if (startNotice && !noticeMatches) setStartNotice(null)
  useEffect(() => {
    if (!startNotice) return
    const invalidate = () => {
      const current = readCurrent()
      const next = patrolStartState(current)
      const retry = startNotice.recovery ? patrolRecoveryState(current, next.mode.kind) : undefined
      if (startNotice.scope !== startNoticeScope(next.token, retry))
        setStartNotice((notice) => notice === startNotice ? null : notice)
    }
    const unsubscribe = [useEngine.subscribe(invalidate), useUi.subscribe(invalidate), qc.getQueryCache().subscribe((event) => {
      if (event.type === 'updated' && ['config', 'health', 'maps', 'routes', 'gates', 'perception-models'].includes(String(event.query.queryKey[0]))) invalidate()
    })]
    return () => unsubscribe.forEach((stop) => stop())
  }, [qc, readCurrent, startNotice])
  const start = async (recoveryKey?: string, todayToken?: string) => {
    if (todayToken && (visit || following || recoveryKey)) return
    if (inFlight.current || preparing) return
    const initialContext = readCurrent()
    if (initialContext.flightMode !== flightMode || (following && recoveryKey !== undefined)) return
    const initial = patrolStartState(initialContext, {}, Boolean(todayToken))
    // 未提交的门控由下方常规提示说明，不作为请求失败。过时的点击不能启动另一条航线。
    if (initial.problem || initial.token !== state.token) return
    if (visit) {
      const issue = patrolVisitProblem(visit.step, initialContext, forcedRounds)
      if (issue) { visit.cancel(issue); return }
    }
    const retry = recoveryKey === undefined ? undefined : patrolRecoveryState(initialContext, initial.mode.kind)
    if (retry && (retry.problem || retry.key !== recoveryKey)) {
      setStartNotice({ scope: startNoticeScope(initial.token, retry), recovery: true, kind: 'cancelled',
        message: '失败航线的恢复状态已变化，请重新检查后再试' })
      return
    }
    inFlight.current = true
    onPreparingChange(true)
    setStartNotice(null)
    setSessionOnly(false)
    // 初始token永不重置。只允许本次明确请求的字段从before变到after；其他变化永久作废。
    let changed = false
    let ownOperation: unknown = null
    const ownWrites: Record<string, PatrolStartWrite> = {}
    const confirmedTransitions = new Set<string>()
    const initialItems = initialContext.schema.data?.categories?.flatMap((category) => category.items) ?? []
    const initialValue = (key: string) => initialItems.find((item) => item.key === key)?.value
    const allowWrite = (key: string, after: unknown) => { ownWrites[key] = { before: initialValue(key), after } }
    const observe = () => {
      const current = readCurrent()
      const next = patrolStartState(current, ownWrites)
      const nextRecovery = retry && patrolRecoveryState(current, next.mode.kind)
      const observedItems = current.schema.data?.categories?.flatMap((category) => category.items) ?? []
      for (const [key, write] of Object.entries(ownWrites)) {
        const matches = JSON.stringify(observedItems.find((item) => item.key === key)?.value) === JSON.stringify(write.after)
        if (matches) confirmedTransitions.add(key)
        else if (confirmedTransitions.has(key)) changed = true
      }
      if (
        visit?.signal.aborted || changed ||
        next.token !== initial.token ||
        (nextRecovery && (nextRecovery.problem || nextRecovery.key !== recoveryKey)) ||
        !current.schema.data?.ready ||
        current.schema.error ||
        current.health.error ||
        current.maps.error ||
        current.routes.error ||
        current.gates.error ||
        next.perceptionProblem ||
        current.mapPending ||
        (current.configPending && ownOperation === null) ||
        current.conversionProblem
      ) {
        changed = true
      }
    }
    const unsubscribe = [
      qc.getQueryCache().subscribe(observe), useEngine.subscribe(observe), useUi.subscribe(observe),
      qc.getMutationCache().subscribe((event) => {
        if (event.type === 'updated' && event.action.type === 'pending' &&
            event.mutation.options.mutationKey?.[0] === 'config-write' &&
            event.mutation.state.variables !== ownOperation) {
          changed = true
        }
      }),
    ]
    const ensureCurrent = () => {
      observe()
      if (!mounted.current || changed) throw new Error(retry
        ? '恢复条件已变化，请重新检查后再试' : '启动条件已变化，请重新检查后开始')
    }
    let phase = '校准策略设置失败'
    try {
      if (initial.calibration?.value !== initial.requiredCalibration) {
        ensureCurrent()
        allowWrite(PATROL_CALIBRATION_KEY, initial.requiredCalibration)
        const operation = { key: PATROL_CALIBRATION_KEY, value: initial.requiredCalibration }
        ownOperation = operation
        const result = await set.mutateAsync(operation)
        ownOperation = null
        if (!result.ok) throw new Error(result.error ?? '后端未确认混合定位')
        const confirmed = result.schema?.categories
          ?.flatMap((category) => category.items)
          .find((item) => item.key === PATROL_CALIBRATION_KEY)
        if (result.schema && (!result.schema.ready || confirmed?.value !== initial.requiredCalibration))
          throw new Error('后端未确认混合定位')
        if (mounted.current) setSessionOnly((value) => value || result.readonly === true || readCurrent().health.data?.readonly === true)
      }
      ensureCurrent()
      const currentContext = readCurrent()
      const current = patrolStartState(currentContext, ownWrites, Boolean(todayToken))
      const currentItems = currentContext.schema.data?.categories?.flatMap((category) => category.items) ?? []
      const confirmedWrites = Object.entries(ownWrites).every(([key, write]) =>
        JSON.stringify(currentItems.find((item) => item.key === key)?.value) === JSON.stringify(write.after))
      if (current.problem || current.calibration?.value !== initial.requiredCalibration || !confirmedWrites)
        throw new Error(current.problem || '后端尚未确认启动配置，请重新开始')
      if (following) {
        phase = '跟飞未开始'
        const route = current.followRoute
        if (!route) throw new Error('请明确勾选一条已保存的录制航线')
        const started = await launchFollow.mutateAsync({ mid: currentContext.mapId, route, stillSelected: () => {
          observe()
          return mounted.current && !changed
        } })
        return { ok: started === true }
      }
      phase = retry ? '恢复失败' : '启动失败'
      const recoveryToken = retry?.recovery?.token
      const force = !retry && !todayToken && forcedRounds !== undefined
      return await cmd.mutateAsync(force || recoveryToken || todayToken || current.perceptionFingerprint ? {
        ...(todayToken ? { retry_today: todayToken } : {}),
        ...(force ? { forced_rounds: forcedRounds } : {}),
        action: 'start',
        ...(current.perceptionFingerprint ? { expected_perception: current.perceptionFingerprint } : {}),
        ...(recoveryToken ? { recovery_token: recoveryToken } : {}),
      } : 'start')
    } catch (error) {
      if (todayToken) void qc.invalidateQueries({ queryKey: ['patrol-retry-today'] })
      visit?.cancel(error instanceof Error ? error.message : '巡航启动失败')
      observe()
      const current = readCurrent()
      const currentState = patrolStartState(current, ownWrites)
      const currentRetry = retry && patrolRecoveryState(current, currentState.mode.kind)
      const sameScope = startNoticeScope(currentState.token, currentRetry) === startNoticeScope(initial.token, retry)
      if (mounted.current && (sameScope || (changed && !following))) {
        // 自己已确认的配置写入会改变实际 token，用写入后的快照显示本次结果。
        const scope = startNoticeScope(patrolStartState(current).token, currentRetry)
        setStartNotice({ scope, recovery: Boolean(retry), kind: changed ? 'cancelled' : 'failure', message: changed
          ? retry ? '恢复已取消：恢复条件已变化，请重新检查后再试' : '启动已取消：启动条件已变化，请重新检查后开始'
          : `${phase}：${error instanceof Error ? error.message : '请重试'}` })
      }
    } finally {
      unsubscribe.forEach((stop) => stop())
      inFlight.current = false
      if (mounted.current) onPreparingChange(false)
    }
  }

  const visit = usePatrolVisit()
  const showToday = !visit && !following && context.page === 'patrol' && state.mode.kind === 'real' &&
    health.data?.readonly !== true && !isTaskActive(snapshot)
  const launch = usePatrolStart(start, schema.isPending || !schema.data?.ready || health.isPending ||
    routes.isPending || maps.isPending || gates.isPending || perceptionModels.isFetching ||
    routes.isFetching || schema.isFetching || health.isFetching || maps.isFetching || gates.isFetching ||
    configPending || mapPending || preparing || followPending || cmd.isPending,
    busy || state.problem ? state.problem || '巡航页暂不可用' : '')
  if (isTaskActive(snapshot)) {
    return (
      <div className="flex flex-col gap-2">
        <div className="flex gap-2">
          <div className="grid flex-1 grid-cols-2 gap-2">
            {snapshot.patrol_loop && <p className="col-span-2 text-xs text-primary">
              强制自动循环 · 第 {snapshot.patrol_loop.round} / {snapshot.patrol_loop.total || '∞'} 轮
              {snapshot.patrol_loop.waiting && ' · 等待重新开始'}
            </p>}
            {snapshot.shutdown_remaining != null ? (
              <p role="status" className="self-center text-sm font-medium text-destructive">
                {snapshot.shutdown_remaining > 0 ? `${snapshot.shutdown_remaining} 秒后请求关机` : '正在请求关机…'}
              </p>
            ) : snapshot.paused ? (
              <Button size="lg" disabled={busy} onClick={() => cmd.mutate('resume')}>
                <Play /> 继续
              </Button>
            ) : snapshot.running ? (
              <Button size="lg" variant="secondary" disabled={busy} onClick={() => cmd.mutate('pause')}>
                <Pause /> 暂停
              </Button>
            ) : (
              <p className="text-xs text-muted-foreground">{snapshot.patrol_loop?.waiting ? '即将从头开始' : snapshot.preparing ? '正在校验并准备任务，可随时停止…' : '任务已启用，等待引擎执行…'}</p>
            )}
            <Button
              size="lg"
              variant="outline"
              className="text-destructive hover:text-destructive"
              disabled={busy}
              onClick={() => cmd.mutate('stop')}
            >
              <Square /> {snapshot.shutdown_remaining != null ? '取消关机' : '停止'}
            </Button>
          </div>
          {settings}
        </div>
        {cmd.error && <p className="text-xs text-destructive">{cmd.error.message}</p>}
      </div>
    )
  }
  const problem = preparing
    ? (following ? '正在准备跟飞，请稍候' : '正在准备巡航，请稍候')
    : state.problem
  // 「未勾选航线」只影响开始按钮的禁用态，不再在底部重复文案。
  const problemHint = problem === '请先勾选至少一条航线' ? '' : problem
  const todayRows = today.data?.routes ?? []
  const failedCount = todayRows.filter((row) => row.failed).length
  const retryProblem = patrolStartState(context, {}, true).problem
  const todayTitle = todayRows.map((row) =>
    [row.map_name, row.name, row.failed ? '失败或中断' : '未执行', row.selected ? '' : '未勾选'].filter(Boolean).join(' · '),
  ).join('\n')
  const recoveryProblem = recoveryState.problem
  const canRecover = !visit && !following && Boolean(recovery && !recoveryProblem && recoveryState.key)
  const description = state.mode.kind === 'demo' ? '演示模式：仅用于界面预览，不会执行线路。'
    : following ? `按录制轨迹跟飞「${state.followRoute?.name || state.followRoute?.id || '未选择'}」` : ''
  return (
    <div className="flex flex-col gap-2">
      {visit && (
        <div className="flex items-center justify-between gap-2 rounded-lg bg-muted px-3 py-2 text-xs">
          <span>工作流 · {visit.step.confirmPatrol ? '调好设置后点开始，完成后自动返回' : '正在准备巡航'}</span>
          <Button size="sm" variant="outline" disabled={preparing || followPending || cmd.isPending}
            onClick={() => visit.cancel('已返回工作流')}>返回工作流</Button>
        </div>
      )}
      {canRecover && recovery && (
        <div id="patrol-recovery-help" className="space-y-1 break-words rounded-xl border border-warning/25 bg-warning/[0.06] px-3 py-2 text-xs leading-relaxed">
          <p className="font-medium">「{recoveryRoute?.name || recovery.route_id}」第 {recovery.waypoint} 航点失败 · {recovery.pending} 条待恢复</p>
          <p>失败处理：{recovery.label}。{recovery.policy === 'rejoin' && '近场接回尚未启用，改用传送（TP）。'}</p>
          <p>从起点传送重跑此线路；已下发或已完成的升降动作不会重发（跳过 {recovery.skipped_altitudes} 个）。</p>
          <p className="font-medium">{RECOVERY_FOCUS_HINT}</p>
        </div>
      )}
      <div className="flex gap-2">
        <Button size="lg" className="relative min-w-0 flex-1 px-2" disabled={busy || Boolean(problem) || visit?.claimed === true} onClick={() => void launch()}>
          {state.selection.count > 0 && (
            <span className="pointer-events-none absolute left-0 top-1/2 w-[34%] -translate-y-1/2 truncate text-center text-[11px] font-normal tabular-nums text-white">
              已选 {state.selection.count} 条航线
            </span>
          )}
          <span className="flex items-center justify-center gap-2 whitespace-nowrap">
            <Play /> {forcedRounds !== undefined ? '开始强制循环' : state.mode.startLabel}
          </span>
        </Button>
        {canRecover && <Button
          size="lg"
          variant="secondary"
          className="min-w-0 flex-1 px-2"
          aria-describedby="patrol-recovery-help"
          disabled={busy || Boolean(problem)}
          onClick={() => { if (recoveryState.key) void start(recoveryState.key) }}
        >
          <RotateCcw /> 失败后继续
        </Button>}
        {settings}
      </div>
      {showToday && (
        <div className="flex items-center gap-2">
          <Button size="sm" variant="outline" className="shrink-0" title={retryProblem || todayTitle}
            disabled={busy || preparing || !!retryProblem || today.isPlaceholderData || today.isFetching || today.isError || !todayRows.length}
            onClick={() => { if (today.data?.token) void start(undefined, today.data.token) }}>
            <RotateCcw /> 重试{todayRows.length > 0 ? ' ' + todayRows.length + ' 条' : ''}
          </Button>
          <span className="min-w-0 text-xs leading-relaxed text-muted-foreground" title={todayTitle}>
            {today.isError ? today.error.message : today.isPending ? '正在核对今日记录…'
              : todayRows.length ? '今日失败或中断 ' + failedCount + ' 条，已选未跑 ' + (todayRows.length - failedCount) + ' 条。仅跑一轮'
              : '今日没有失败或勾选后未跑的航线'}
            {todayRows.some((row) => !row.selected) && <strong className="block text-warning">包含已取消勾选的失败航线</strong>}
          </span>
        </div>
      )}
      {(problemHint || description) && <p className="text-center text-xs text-muted-foreground">{problemHint || description}</p>}
      {sessionOnly && (
        <p role="status" className="text-center text-xs text-muted-foreground">
          只读模式：已确认配置仅对当前会话生效，未写盘。
        </p>
      )}
      {noticeMatches && (startNotice.kind === 'failure' ? !problemHint && (
        <p role="alert" className="text-center text-xs text-destructive">{startNotice.message}</p>
      ) : (
        <p role="status" className="text-center text-xs text-muted-foreground">{startNotice.message}</p>
      ))}
    </div>
  )
}
