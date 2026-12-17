import { ChildSessionPanel } from './ChildSessionPanel'
import { AboutPage } from './AboutPage'
import { AppearancePage } from './AppearancePage'
import { StoragePage } from './StoragePage'
import { SpecialKiboAlarmSettings } from './SpecialKiboAlarmSettings'
import { BackgroundAutoMuteSettings } from './BackgroundAutoMuteSettings'
import { OcrEngineSettings } from './OcrEngineSettings'
import { ResourceSetupPanel } from '@/features/setup/ResourceSetupPanel'
import { OptimizationModules } from './OptimizationModules'
import { TriangleAlert } from 'lucide-react'
import { useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { Segmented } from '@/components/ui/segmented'
import { Switch } from '@/components/ui/switch'
import { Badge } from '@/components/ui/badge'
import { ConfigRow } from '@/features/config/ConfigField'
import { useConfigPending, useConfigSchema, useConfigSet, useHealth, useMapPending, usePerceptionModels } from '@/lib/queries'
import { cn } from '@/lib/utils'
import { useUi } from '@/stores/ui'
import { useEngine } from '@/stores/engine'
import {
  isTaskActive, perceptionControlOptions, PATROL_SCHEME_KEY,
  PERCEPTION_MODE_KEY, PERCEPTION_MODEL_KEY, PERCEPTION_EXISTING, PERCEPTION_SHADOW, PERCEPTION_EGG_TRIAL,
} from '@/lib/patrol-state'
import type { ConfigItem } from '@/lib/types'
import { applicabilityLabels, configApplicability, visibleConfigCategories } from '@/lib/config-visibility'

/* 只保存用户明确选择的识别方式；模型、导航与启动门控保持独立。 */
const LOCALIZER_SCHEME_KEY = '小地图定位方案'
const LOCALIZER_SCHEME_OPTIONS = [
  { value: 'default', label: '默认(AA)', disabled: false },
  { value: 'sift_b', label: '方案B(纯SIFT)', disabled: false },
  { value: 'loftr_c', label: '方案C(LoFTR)', disabled: true },
  { value: 'direct_d', label: '方案D(直接法)', disabled: false },
  { value: 'spectral_e', label: '方案E(多通道FFT)', disabled: false },
  { value: 'phase_f', label: '方案F(相位相关)', disabled: false },
] as const
const LOCALIZER_SCHEME_DESC: Record<string, string> = {
  default: '默认主干：AA 走廊 SIFT 定位 + 稠密兜底。',
  sift_b: '方案 B：纯 SIFT 环形平移投票（关闭稠密兜底，用于对照基准）。',
  loftr_c: '方案 C：LoFTR 深度特征匹配（依赖 PyTorch/CUDA 与外部权重，当前不可用）。',
  direct_d: '方案 D：3 层金字塔高斯-牛顿直接法梯度对齐 + Huber 鲁棒权重（底图特征预缓存，连续亚像素收敛）。',
  spectral_e: '方案 E：多通道掩膜 FFT 归一化互相关 + CIELAB 色度 + 航向椭圆门控。',
  phase_f: '方案 F：频域 FFT 相位相关主力（平滑环形余弦窗，~13ms）+ 失配自动 SIFT → 多通道 FFT 双重兜底。',
}

function LocalizerSchemeControl({ item, locked }: { item: ConfigItem; locked: boolean }) {
  const health = useHealth()
  const save = useConfigSet()
  const configPending = useConfigPending()
  const mapPending = useMapPending()
  const inFlight = useRef(false)
  const [sessionOnly, setSessionOnly] = useState(false)
  const [saveError, setSaveError] = useState('')
  const disabled = locked || configPending || mapPending || save.isPending
  const cur = String(item.value || 'default')
  const change = async (value: string) => {
    const opt = LOCALIZER_SCHEME_OPTIONS.find((o) => o.value === value)
    if (disabled || inFlight.current || value === cur || !opt || opt.disabled) return
    inFlight.current = true
    setSessionOnly(false)
    setSaveError('')
    try {
      const result = await save.mutateAsync({ key: LOCALIZER_SCHEME_KEY, value })
      setSessionOnly(health.data?.readonly === true || result.readonly === true)
    } catch (error) {
      setSaveError(`配置保存失败：${error instanceof Error ? error.message : '请重试'}`)
    } finally {
      inFlight.current = false
    }
  }
  return (
    <div data-config-key={item.key} className="space-y-2 border-b border-border/60 py-4">
      <h3 className="text-sm font-medium">小地图定位方案 <span className="text-xs font-normal text-warning">实验性</span></h3>
      <Segmented
        aria-label="小地图定位方案"
        className="flex-wrap"
        value={cur}
        options={LOCALIZER_SCHEME_OPTIONS.map((o) => ({ ...o, disabled: disabled || o.disabled }))}
        onValueChange={(value) => void change(value)}
      />
      <p className="text-xs text-muted-foreground">{LOCALIZER_SCHEME_DESC[cur] ?? LOCALIZER_SCHEME_DESC.default}</p>
      <p className="text-[11px] text-muted-foreground/80">方案 C（LoFTR）暂不可用已置灰；切换后在下一轮巡航生效。</p>
      {sessionOnly && <p role="status" className="text-xs text-muted-foreground">只读模式：已确认的配置仅对当前会话生效，未写盘。</p>}
      {saveError && <p role="alert" className="text-xs text-destructive">{saveError}</p>}
    </div>
  )
}

function PerceptionModeControl({ item, scheme, locked }: { item: ConfigItem; scheme: unknown; locked: boolean }) {
  const health = useHealth()
  const save = useConfigSet()
  const configPending = useConfigPending()
  const mapPending = useMapPending()
  const inFlight = useRef(false)
  const [sessionOnly, setSessionOnly] = useState(false)
  const [saveError, setSaveError] = useState('')
  const disabled = locked || configPending || mapPending || save.isPending
  const options = perceptionControlOptions(item, scheme)
  const change = async (value: string) => {
    if (disabled || inFlight.current || value === item.value || !options.some((option) => option.value === value && !option.disabled)) return
    inFlight.current = true
    setSessionOnly(false)
    setSaveError('')
    try {
      const result = await save.mutateAsync({ key: PERCEPTION_MODE_KEY, value })
      setSessionOnly(health.data?.readonly === true || result.readonly === true)
    } catch (error) {
      setSaveError(`配置保存失败：${error instanceof Error ? error.message : '请重试'}`)
    } finally {
      inFlight.current = false
    }
  }
  return (
    <div data-config-key={item.key} className="space-y-2 border-b border-border/60 py-4">
      <h3 className="text-sm font-medium">发现识别方式 <span className="text-xs font-normal text-warning">实验性</span></h3>
      <Segmented
        aria-label="发现识别方式"
        value={String(item.value)}
        options={options.map((option) => ({ ...option, disabled: disabled || option.disabled }))}
        onValueChange={(value) => void change(value)}
      />
      {item.value === PERCEPTION_EXISTING && <p className="text-xs text-muted-foreground">标准识别无需选择模型。</p>}
      {item.value === PERCEPTION_SHADOW && <p className="text-xs text-warning">同帧对照仅记录差异，发现结果仍使用标准识别。</p>}
      {item.value === PERCEPTION_EGG_TRIAL && <p className="text-xs text-warning">蛋模型试用只增强蛋识别；推荐导航的连续识别按同一原帧融合规则，不重复计票。模型失败会明确降级到规则识别，仍须通过多帧与坐标检查；效果待验证。</p>}
      {sessionOnly && <p role="status" className="text-xs text-muted-foreground">只读模式：已确认的配置仅对当前会话生效，未写盘。</p>}
      {saveError && <p role="alert" className="text-xs text-destructive">{saveError}</p>}
    </div>
  )
}

/* 文件目录与策略的只读状态；加载页面不补写选择，也不执行推理预热。 */
function PerceptionModelControl({ item, locked }: { item: ConfigItem; locked: boolean }) {
  const models = usePerceptionModels(true)
  const save = useConfigSet()
  const pending = useConfigPending()
  const mapPending = useMapPending()
  const inFlight = useRef(false)
  const [sessionOnly, setSessionOnly] = useState(false)
  const [saveError, setSaveError] = useState('')
  const reference = typeof item.value === 'string' ? item.value : ''
  const rows = models.data?.models ?? []
  const selected = rows.find((row) => row.id === reference)
  const disabled = locked || pending || mapPending || save.isPending
  const change = async (value: string) => {
    if (disabled || inFlight.current || value === reference) return
    if (value && !rows.some((row) => row.id === value)) return
    inFlight.current = true
    setSaveError('')
    setSessionOnly(false)
    try {
      const result = await save.mutateAsync({ key: PERCEPTION_MODEL_KEY, value })
      setSessionOnly(result.readonly === true)
    } catch (error) {
      setSaveError(`模型选择保存失败：${error instanceof Error ? error.message : '请重试'}`)
    } finally {
      inFlight.current = false
    }
  }
  const status = models.error ? `模型状态读取失败：${models.error.message}`
    : models.isPending ? '正在读取本地模型文件…'
    : !reference ? '尚未选择模型（标准识别不需要模型）。'
    : !selected ? '已保存的模型不在当前目录中，请重新选择或清空。'
    : !selected.usable ? selected.reason || '模型文件未通过校验'
    : models.data?.selected.model_ref === reference && !models.data.selected.ready
      ? models.data.selected.reason || '当前模型选择未通过校验'
      : '目录元数据与文件校验已返回；推理初始化及识别效果尚未验证。'
  return (
    <div data-config-key={item.key} className="space-y-2 border-b border-border/60 py-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium">发现识别模型 <span className="text-xs font-normal text-warning">实验性</span></h3>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="ghost" disabled={models.isFetching} onClick={() => void models.refetch()}>刷新状态</Button>
          <Button size="sm" variant="ghost" disabled={disabled || !reference} onClick={() => void change('')}>恢复默认</Button>
        </div>
      </div>
      <Select
        aria-label="发现识别模型"
        value={reference || undefined}
        placeholder="未选择本地模型"
        options={[
          ...(reference && !selected ? [{ value: reference, label: '已保存模型不可用' }] : []),
          ...rows.map((row) => ({ value: row.id, label: `${row.label}${row.version ? ` · ${row.version}` : ''}${row.usable ? '' : '（不可用）'}${row.development ? ' · 开发模型' : ''}` })),
        ]}
        disabled={disabled || models.isPending || Boolean(models.error) || !rows.length}
        onValueChange={(value) => void change(value)}
      />
      <p role={models.error ? 'alert' : 'status'} className="text-xs leading-relaxed text-muted-foreground">{status}</p>
      {selected && <p className="text-xs text-muted-foreground">{selected.backend} · {selected.device} · 策略 {selected.policy_version}</p>}
      {selected?.development && <p className="text-xs text-warning">开发模型：尚未完成校准，分数仅供参考。</p>}
      <p className="text-xs leading-relaxed text-muted-foreground">固定 OpenVINO CPU 后端与试验策略。上方选择“同帧对照”或“蛋模型试用”后才使用模型；恢复默认仅清空模型选择。</p>
      {sessionOnly && <p role="status" className="text-xs text-muted-foreground">只读模式：选择仅对当前会话生效，未写盘。</p>}
      {saveError && <p role="alert" className="text-xs text-destructive">{saveError}</p>}
    </div>
  )
}

/* 设置整页：5 个职责清晰的一级页（解锁后显示第 6 个实验性选项），所有设置项直接展开不折叠。 */
export function SettingsPage() {
  const schema = useConfigSchema()
  const locked = useEngine((state) => isTaskActive(state.snapshot))
  const childSessionLocked = useEngine((state) => isTaskActive(state.snapshot) || state.snapshot.recording_active === true)
  const { settingsSection, setSettingsSection, experimentalUnlocked, showTerrain3D, setShowTerrain3D, showGathering, setShowGathering, showWorkflows, setShowWorkflows } = useUi()
  const cats = visibleConfigCategories(schema.data?.categories, schema.data?.experiments, experimentalUnlocked)

  const resolveTab = (raw: string): 'general' | 'keybindings' | 'flight-patrol' | 'environment' | 'debug-about' | 'experimental' => {
    if (raw === 'experimental' && experimentalUnlocked) return 'experimental'
    if (raw === 'keybindings') return 'keybindings'
    if (raw === 'flight-patrol' || raw === 'flight' || raw === 'patrol' || raw === 'error-control') return 'flight-patrol'
    if (raw === 'environment' || raw === 'resources' || raw === 'storage' || raw === 'child-session') return 'environment'
    if (raw === 'debug-about' || raw === 'about' || raw === 'safety' || raw === 'debug') return 'debug-about'
    return 'general'
  }

  const activeTab = resolveTab(settingsSection)
  const [envSubTab, setEnvSubTab] = useState<'resources' | 'storage' | 'child-session'>(
    settingsSection === 'child-session' ? 'child-session' : settingsSection === 'storage' ? 'storage' : 'resources',
  )
  const effectiveEnvTab: 'resources' | 'storage' | 'child-session' =
    settingsSection === 'child-session'
      ? 'child-session'
      : settingsSection === 'storage'
        ? 'storage'
        : settingsSection === 'resources'
          ? 'resources'
          : envSubTab

  const tabs: { key: ReturnType<typeof resolveTab>; title: string }[] = [
    { key: 'general', title: '通用与外观' },
    { key: 'keybindings', title: '按键与热键' },
    { key: 'flight-patrol', title: '飞控与巡航' },
    { key: 'environment', title: '运行环境' },
    { key: 'debug-about', title: '调试与关于' },
    ...(experimentalUnlocked ? [{ key: 'experimental' as const, title: '实验性选项' }] : []),
  ]

  const catByKey = (key: string) => cats.find((c) => c.key === key)
  const generalCat = catByKey('general')
  const keybindingsCat = catByKey('keybindings')
  const flightPatrolCat = catByKey('flight-patrol')
  const debugCat = catByKey('debug')
  const experimentalCat = catByKey('experimental')

  const rawItems = schema.data?.categories?.flatMap((category) => category.items) ?? []
  const localizerScheme = activeTab === 'experimental' ? rawItems.find((item) => item.key === LOCALIZER_SCHEME_KEY) : undefined
  const perceptionMode = activeTab === 'experimental' ? rawItems.find((item) => item.key === PERCEPTION_MODE_KEY) : undefined
  const perceptionModel = activeTab === 'experimental' ? experimentalCat?.items.find((item) => item.key === PERCEPTION_MODEL_KEY) : undefined
  const patrolScheme = rawItems.find((item) => item.key === PATROL_SCHEME_KEY)?.value

  const renderCategoryItems = (cat: typeof generalCat) => {
    if (!cat) return null
    if (cat.subgroups && cat.subgroups.length > 0) {
      return (
        <div className="space-y-6 pt-2">
          {cat.subgroups.map((sg) => {
            if (!sg.items.length) return null
            return (
              <div key={sg.title}>
                <h3 className="mb-1 border-b border-border/60 pb-1.5 text-xs font-semibold tracking-wide text-muted-foreground">
                  {sg.title}
                </h3>
                {sg.items.map((item) => (
                  <ConfigRow key={item.key} item={item} />
                ))}
              </div>
            )
          })}
        </div>
      )
    }
    return (
      <div>
        {cat.items.map((item) => (
          <ConfigRow key={item.key} item={item} />
        ))}
      </div>
    )
  }

  return (
    <div className="flex h-full">
      <aside className="w-56 shrink-0 overflow-y-auto border-r px-3 py-6">
        <h1 className="mb-4 px-3 text-lg font-semibold tracking-tight">设置</h1>
        <nav aria-label="设置分类" className="flex flex-col gap-1">
          {tabs.map((tab) => (
            <button
              key={tab.key}
              aria-current={activeTab === tab.key ? 'page' : undefined}
              onClick={() => setSettingsSection(tab.key)}
              className={cn(
                'flex h-9 items-center gap-2 rounded-xl px-3 text-left text-sm outline-none transition-colors focus-visible:ring-[3px] focus-visible:ring-ring',
                activeTab === tab.key
                  ? 'bg-accent font-medium text-accent-foreground'
                  : 'text-muted-foreground hover:bg-muted hover:text-foreground',
              )}
            >
              {tab.title}
            </button>
          ))}
          {!schema.data?.ready && (
            <p className="px-3 py-2 text-xs text-muted-foreground">
              {schema.error?.message ?? schema.data?.hint ?? '加载任务配置…'}
            </p>
          )}
        </nav>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-3xl px-10 py-8">
          {activeTab === 'general' && (
            <div className="space-y-8">
              <AppearancePage />

              <section aria-labelledby="settings-general-game" className="border-t border-border/60 pt-6">
                <header className="mb-2 flex items-center gap-3">
                  <h2 id="settings-general-game" className="flex-1 text-lg font-semibold tracking-tight">
                    游戏与画面
                  </h2>
                  {schema.data?.readonly && <Badge tone="warning">演示模式 · 修改不写盘</Badge>}
                </header>
                {locked && (
                  <p role="status" className="mb-3 text-xs text-warning">
                    任务已启用，请停止后修改配置或恢复默认。
                  </p>
                )}
                {generalCat ? (
                  <fieldset disabled={locked} className={cn(locked && 'opacity-60')}>
                    {renderCategoryItems(generalCat)}
                  </fieldset>
                ) : (
                  <p className="text-xs text-muted-foreground">{schema.error?.message ?? '读取任务参数…'}</p>
                )}
              </section>

              <section aria-labelledby="settings-general-audio" className="border-t border-border/60 pt-6">
                <h2 id="settings-general-audio" className="mb-2 text-lg font-semibold tracking-tight">
                  提醒与音频体验
                </h2>
                <SpecialKiboAlarmSettings locked={locked} />
                <BackgroundAutoMuteSettings />
                <OcrEngineSettings />
              </section>
            </div>
          )}

          {activeTab === 'keybindings' && (
            <section aria-labelledby="settings-keybindings">
              {locked && (
                <p role="status" className="mb-3 text-xs text-warning">
                  任务已启用，请停止后修改配置或恢复默认。
                </p>
              )}
              <header className="mb-2 flex items-center gap-3">
                <h2 id="settings-keybindings" className="flex-1 text-xl font-semibold tracking-tight">
                  按键与热键
                </h2>
                {schema.data?.readonly && <Badge tone="warning">演示模式 · 修改不写盘</Badge>}
              </header>
              <p className="text-sm leading-relaxed text-muted-foreground">
                {keybindingsCat?.desc ?? '设置全局开始/停止任务快捷键、游戏内动作键位以及录制辅助按键。'}
              </p>
              {keybindingsCat ? (
                <>
                  {(() => {
                    const gameItems = keybindingsCat.items.filter((it) => it.type === 'game_key')
                    const byKey = new Map<string, string[]>()
                    for (const it of gameItems) {
                      const k = String(it.value ?? '').trim().toLowerCase()
                      if (!k) continue
                      const list = byKey.get(k) ?? []
                      list.push(it.label)
                      byKey.set(k, list)
                    }
                    const dupes = [...byKey.entries()].filter(([, labels]) => labels.length > 1)
                    return (
                      <div className="mt-3 space-y-2">
                        <p className="rounded-lg bg-muted px-3.5 py-2.5 text-xs leading-relaxed text-muted-foreground">
                          点击输入框后直接按下目标按键即可换绑（按 Esc 取消）。游戏内按键需与游戏设置保持一致，修改后将在下次启动任务时生效。
                        </p>
                        {dupes.length > 0 && (
                          <p role="alert" className="rounded-lg border border-warning/40 bg-warning/10 px-3.5 py-2 text-xs leading-relaxed text-warning">
                            检测到重复按键：{dupes.map(([k, labels]) => `${k.toUpperCase()}（${labels.join('、')}）`).join('；')}，请确认是否需要调整。
                          </p>
                        )}
                      </div>
                    )
                  })()}
                  <fieldset disabled={locked} className={cn('mt-4', locked && 'opacity-60')}>
                    {renderCategoryItems(keybindingsCat)}
                  </fieldset>
                </>
              ) : (
                <p className="mt-4 text-sm text-muted-foreground">{schema.error?.message ?? '读取按键配置…'}</p>
              )}
            </section>
          )}

          {activeTab === 'flight-patrol' && (
            <section aria-labelledby="settings-flight-patrol">
              {locked && (
                <p role="status" className="mb-3 text-xs text-warning">
                  任务已启用，请停止后修改配置或恢复默认。
                </p>
              )}
              <header className="mb-2 flex items-center gap-3">
                <h2 id="settings-flight-patrol" className="flex-1 text-xl font-semibold tracking-tight">
                  飞控与巡航
                </h2>
                {schema.data?.readonly && <Badge tone="warning">演示模式 · 修改不写盘</Badge>}
              </header>
              <p className="text-sm leading-relaxed text-muted-foreground">
                {flightPatrolCat?.desc ?? '统一管理起飞移动、镜头过点、快速扫描定位以及异常保护恢复。'}
              </p>
              <p className="mt-3 rounded-lg bg-muted px-3.5 py-2.5 text-xs leading-relaxed text-muted-foreground">
                小地图持续定位，证据不足时用大地图复核；地图和航线在巡航页选择。所有参数已直接展开，无需逐层折叠查找。
              </p>
              {flightPatrolCat ? (
                <fieldset disabled={locked} className={cn('mt-4', locked && 'opacity-60')}>
                  {renderCategoryItems(flightPatrolCat)}
                </fieldset>
              ) : (
                <p className="mt-4 text-sm text-muted-foreground">{schema.error?.message ?? '读取飞控与巡航配置…'}</p>
              )}
            </section>
          )}

          {activeTab === 'environment' && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border/60 pb-4">
                <div>
                  <h2 className="text-xl font-semibold tracking-tight">运行环境</h2>
                  <p className="mt-1 text-xs text-muted-foreground">管理本地底图/模型资源以及后台子会话独立运行环境。</p>
                </div>
                <Segmented
                  aria-label="运行环境子页"
                  value={effectiveEnvTab}
                  options={[
                    { value: 'resources', label: '运行资源' },
                    { value: 'storage', label: '存储管理' },
                    { value: 'child-session', label: '后台子会话' },
                  ]}
                  onValueChange={(value) => {
                    const next = value === 'child-session' ? 'child-session' : 'resources'
                    setEnvSubTab(next)
                    setSettingsSection(next)
                  }}
                />
              </div>
              {effectiveEnvTab === 'resources' ? (
                <ResourceSetupPanel />
              ) : effectiveEnvTab === 'storage' ? (
                <StoragePage locked={childSessionLocked} />
              ) : (
                <ChildSessionPanel locked={childSessionLocked} />
              )}
            </div>
          )}

          {activeTab === 'debug-about' && (
            <div className="space-y-8">
              <section aria-labelledby="settings-debug">
                {locked && (
                  <p role="status" className="mb-3 text-xs text-warning">
                    任务已启用，请停止后修改配置或恢复默认。
                  </p>
                )}
                <header className="mb-2 flex items-center gap-3">
                  <h2 id="settings-debug" className="flex-1 text-xl font-semibold tracking-tight">
                    排查与调试开关
                  </h2>
                  {schema.data?.readonly && <Badge tone="warning">演示模式 · 修改不写盘</Badge>}
                </header>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  {debugCat?.desc ?? '排查定位与识别问题时使用的辅助开关，日常建议保持关闭。'}
                </p>
                {debugCat ? (
                  <fieldset disabled={locked} className={cn('mt-3', locked && 'opacity-60')}>
                    {renderCategoryItems(debugCat)}
                  </fieldset>
                ) : (
                  <p className="mt-3 text-xs text-muted-foreground">{schema.error?.message ?? '读取调试开关…'}</p>
                )}
              </section>

              <div className="border-t border-border/60 pt-6">
                <AboutPage />
              </div>
            </div>
          )}

          {activeTab === 'experimental' && experimentalCat && (
            <section aria-labelledby="settings-experimental">
              {locked && (
                <p role="status" className="mb-3 text-xs text-warning">
                  任务已启用，请停止后修改配置或恢复默认。
                </p>
              )}
              <header className="mb-2 flex items-center gap-3">
                <TriangleAlert aria-hidden="true" className="size-4 text-warning" />
                <h2 id="settings-experimental" className="flex-1 text-xl font-semibold tracking-tight">
                  {experimentalCat.title}
                </h2>
                {schema.data?.readonly && <Badge tone="warning">演示模式 · 修改不写盘</Badge>}
              </header>
              <p className="text-sm leading-relaxed text-muted-foreground">{experimentalCat.desc}</p>

              <div className="mt-4 divide-y divide-border/60 border-t border-border/60">
                <div className="flex items-center justify-between gap-4 py-4">
                  <div className="min-w-0 space-y-1">
                    <h3 className="text-sm font-medium">3D地形 <span className="text-xs font-normal text-warning">实验性</span></h3>
                    <p className="text-xs leading-relaxed text-muted-foreground">在左侧导航栏显示「地形」页面（3D 地形模型与航线高度剖面）。</p>
                  </div>
                  <Switch checked={showTerrain3D} onCheckedChange={setShowTerrain3D} aria-label="3D地形" />
                </div>
                <div className="flex items-center justify-between gap-4 py-4">
                  <div className="min-w-0 space-y-1">
                    <h3 className="text-sm font-medium">采集 <span className="text-xs font-normal text-warning">实验性</span></h3>
                    <p className="text-xs leading-relaxed text-muted-foreground">在左侧导航栏显示「采集」页面（自动采集路线与资源点追踪）。</p>
                  </div>
                  <Switch checked={showGathering} onCheckedChange={setShowGathering} aria-label="采集页面" />
                </div>
                <div className="flex items-center justify-between gap-4 py-4">
                  <div className="min-w-0 space-y-1">
                    <h3 className="text-sm font-medium">任务编排 <span className="text-xs font-normal text-warning">实验性</span></h3>
                    <p className="text-xs leading-relaxed text-muted-foreground">在左侧导航栏显示「任务编排」页面（串联多个子任务的自动化流水线）。</p>
                  </div>
                  <Switch checked={showWorkflows} onCheckedChange={setShowWorkflows} aria-label="任务编排页面" />
                </div>
              </div>
              <details className="border-t border-border/60 pt-3">
                <summary className="cursor-pointer rounded-lg py-2 text-sm font-medium outline-none focus-visible:ring-[3px] focus-visible:ring-ring">全部配置的适用范围（只读）</summary>
                <p className="my-2 text-xs leading-relaxed text-muted-foreground">说明各配置当前由哪些功能读取；仅描述配置关系，不代表已验证的效果。</p>
                <dl className="divide-y divide-border/60">
                  {rawItems.map((item) => {
                    const applicability = configApplicability(item)
                    return (
                      <div key={item.key} className="space-y-1 py-3 text-xs leading-relaxed">
                        <dt className="font-medium">{item.label} · {applicabilityLabels[applicability?.status ?? 'unknown']}</dt>
                        <dd className="text-muted-foreground">{applicability?.scope ?? '适用范围待核对'}</dd>
                        <dd className="text-muted-foreground">消费者：{applicability?.consumer ?? '尚未登记消费者'}</dd>
                        <dd className="text-muted-foreground">{applicability?.reason ?? '服务端尚未提供适用范围，不推断已经生效。'}</dd>
                        {applicability?.context_reason && <dd className="text-warning">当前组合不能新启动：{applicability.context_reason}</dd>}
                      </div>
                    )
                  })}
                </dl>
              </details>
              <OptimizationModules catalog={schema.data?.experiments} items={rawItems} locked={locked} />

              <fieldset disabled={locked} className={cn('mt-3', locked && 'opacity-60')}>
                {localizerScheme && <LocalizerSchemeControl item={localizerScheme} locked={locked} />}
                {perceptionMode && <PerceptionModeControl item={perceptionMode} scheme={patrolScheme} locked={locked} />}
                {perceptionModel && <PerceptionModelControl item={perceptionModel} locked={locked} />}
                {experimentalCat.items
                  .filter((item) => item !== perceptionModel && item !== localizerScheme)
                  .map((item) => (
                    <ConfigRow key={item.key} item={item} />
                  ))}
              </fieldset>
            </section>
          )}
        </div>
      </main>
    </div>
  )
}
