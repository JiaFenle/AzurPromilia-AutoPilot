import { useState, type ReactNode } from 'react'
import { ChevronDown, ChevronRight, Hexagon, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { FarmProfile, Route } from '@/lib/types'
import { useRouteDraft } from '@/stores/routeDraft'

export const DEFAULT_FARM_PROFILE: FarmProfile = {
  purpose: 'shiny',
  loop_mode: 'once',
  loop_value: 1,
  roam_shape: 'zone',
  fence_radius_m: 20,
  actions: ['2', 'e', 'r', '1', 'q', 'e', 'lmb', 'lmb', 'lmb', 'r', '3', 'e', '1'],
  target_name: '',
  scan_switch_enabled: true,
  refresh_interval_s: 0,
  refresh_keys: ['1', '2', '3'],
  suspected_action: 'pause',
  use_q: true,
  use_e: true,
  use_r: true,
  smart_mash: true,
  smart_mash_chars: [1],
  smart_mash_main_char: 1,
  smart_mash_main_s: 24,
  smart_mash_sub_s: 6,
  smart_mash_combo_char: 1,
  smart_mash_combo: ['lmb_hold', 'wait05', 'lmb', 'lmb', 'lmb', 'lmb', 'lmb'],
  smart_mash_r_after_s: 3.0,
  smart_mash_e_after_s: 1.5,
  step_interval_ms: 140,
  lmb_hold_s: 0.65,
  ranged_pull_char: 1,
  ranged_pull_next_char: 0,
  auto_f_break: true,
  auto_ult_switch: false,
  low_hp_switch: true,
  death_retry_count: 0,
  rotation_name: '智能滚键盘',
  char_roles: { '1': '主C', '2': '辅助', '3': '副C' },
  realtime_astar: true,
}

const ROTATION_PREFS_KEY = 'apap:shiny-rotation-prefs:v1'

const ROTATION_PREF_KEYS: (keyof FarmProfile)[] = [
  'smart_mash',
  'use_q',
  'use_e',
  'use_r',
  'scan_switch_enabled',
  'smart_mash_chars',
  'smart_mash_main_char',
  'smart_mash_main_s',
  'smart_mash_sub_s',
  'smart_mash_combo_char',
  'smart_mash_combo',
  'smart_mash_r_after_s',
  'smart_mash_e_after_s',
  'step_interval_ms',
  'lmb_hold_s',
  'ranged_pull_char',
  'ranged_pull_next_char',
  'death_retry_count',
  'auto_f_break',
  'auto_ult_switch',
  'low_hp_switch',
  'actions',
  'rotation_name',
  'refresh_interval_s',
  'refresh_keys',
]

export function loadSavedRotationPrefs(): Partial<FarmProfile> {
  try {
    const raw = window.localStorage.getItem(ROTATION_PREFS_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return {}
    const out: Partial<FarmProfile> = {}
    for (const k of ROTATION_PREF_KEYS) {
      if (parsed[k] !== undefined) {
        ;(out as Record<string, unknown>)[k] = parsed[k]
      }
    }
    return out
  } catch {
    return {}
  }
}

export function saveRotationPrefs(fp: FarmProfile): void {
  try {
    const payload: Record<string, unknown> = {}
    for (const k of ROTATION_PREF_KEYS) {
      if (fp[k] !== undefined) payload[k] = fp[k]
    }
    window.localStorage.setItem(ROTATION_PREFS_KEY, JSON.stringify(payload))
  } catch {
    // 忽略受限环境下的 localStorage 写入失败
  }
}

export function defaultFarmProfileWithPrefs(): FarmProfile {
  const saved = loadSavedRotationPrefs()
  return {
    ...DEFAULT_FARM_PROFILE,
    ...saved,
    actions: [...(saved.actions ?? DEFAULT_FARM_PROFILE.actions)],
    refresh_keys: [...(saved.refresh_keys ?? DEFAULT_FARM_PROFILE.refresh_keys)],
    smart_mash: saved.smart_mash ?? true,
    smart_mash_chars: [...(saved.smart_mash_chars ?? DEFAULT_FARM_PROFILE.smart_mash_chars ?? [1, 2, 3])],
  }
}

export function FarmProfileEditor({
  route,
  disabled,
  hardFenceHeader,
  hardFenceDrawer,
  onToggleSoftFenceEdit,
  onSelectSoftZone,
}: {
  route: Route
  disabled?: boolean
  hardFenceHeader?: ReactNode
  hardFenceDrawer?: ReactNode
  onToggleSoftFenceEdit?: () => void
  onSelectSoftZone?: (wpId: string, x: number, y: number) => void
}) {
  const draft = useRouteDraft()
  const [softPanelOpen, setSoftPanelOpen] = useState(false)
  const fp = route.farm_profile
  if (!fp) return null

  const softZones = route.waypoints
    .map((w, idx) => ({ w, idx }))
    .filter(({ w, idx }) => idx > 0 && ((w.farm_fence_radius_m ?? 0) > 0 || (w.farm_seconds ?? 0) > 0 || (w.soft_fence?.length ?? 0) >= 3))
  const softEditing = draft.fenceEditMode === 'soft_fence'

  return (
    <div className="shrink-0 space-y-1 bg-background px-3 py-1 text-xs">
        <fieldset disabled={disabled} className="space-y-1">
          {/* 软围栏（左）与硬围栏（右）统一并排单行；硬围栏按钮较多，略向右分配更宽比例防文字省略 */}
          <div className="grid grid-cols-[minmax(0,0.8fr)_minmax(0,1.2fr)] gap-1.5">
            <div className="flex min-w-0 items-center justify-between gap-1 rounded-md border border-amber-500/25 bg-amber-500/5 px-1.5 py-0.5">
              <button
                type="button"
                className="inline-flex min-w-0 items-center gap-1 text-xs font-medium text-foreground"
                title="展开或收起软围栏详情"
                onClick={() => setSoftPanelOpen((v) => !v)}
              >
                <Hexagon className="size-3.5 shrink-0 text-amber-500" />
                <span className="whitespace-nowrap">软围栏</span>
                <span className="shrink-0 rounded bg-amber-500/15 px-1 py-px font-mono text-[10px] text-amber-700 dark:text-amber-300">
                  {softZones.length}
                </span>
                {softPanelOpen ? (
                  <ChevronDown className="size-3 shrink-0 text-muted-foreground" />
                ) : (
                  <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
                )}
              </button>
              {onToggleSoftFenceEdit && (
                <Button
                  type="button"
                  size="sm"
                  variant={softEditing ? 'default' : 'outline'}
                  className="h-5 shrink-0 px-1.5 text-[10px]"
                  onClick={onToggleSoftFenceEdit}
                >
                  {softEditing ? '编辑中' : '编辑'}
                </Button>
              )}
            </div>

            {hardFenceHeader}
          </div>

          {/* 软围栏展开详情（硬围栏同款灰字说明 + 据点列表） */}
          {softPanelOpen && (
            <div className="space-y-1 rounded-lg border border-amber-500/25 bg-amber-500/5 px-2.5 py-1.5">
              {softZones.length === 0 ? (
                <p className="text-[11px] text-muted-foreground">
                  暂无软围栏。在下方节点列表中勾选「设为多边形软围栏据点」即可默认生成 20m 多边形围栏，并在地图上拖动顶点微调。
                </p>
              ) : (
                <>
                  <p className="text-[11px] text-muted-foreground">
                    新建软围栏默认 20m，勾选节点「设为多边形软围栏据点」即可增删；点击下方据点可定位并拖点编辑。
                  </p>
                  <div className="flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                    {softZones.map(({ w, idx }) => {
                      const active = draft.selected === w.id
                      return (
                        <span
                          key={w.id}
                          className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] ${
                            active
                              ? 'border-amber-500 bg-amber-500/15 text-amber-700 dark:text-amber-300'
                              : 'border-border bg-background text-foreground'
                          }`}
                        >
                          <button
                            type="button"
                            onClick={() => onSelectSoftZone?.(w.id, w.x, w.y)}
                          >
                            {w.name || `节点 #${idx + 1}`} ({w.soft_fence?.length ?? 0}点)
                          </button>
                          <button
                            type="button"
                            title="移除该节点的软围栏与巡逻环"
                            className="text-muted-foreground hover:text-destructive"
                            onClick={() =>
                              draft.edit((r) => {
                                const target = r.waypoints.find((x) => x.id === w.id)
                                if (!target) return
                                target.farm_fence_radius_m = 0
                                target.farm_seconds = 0
                                target.farm_idle_leave_s = 0
                                target.soft_fence = undefined
                                target.patrol_loop = undefined
                              })
                            }
                          >
                            <X className="size-2.5" />
                          </button>
                        </span>
                      )
                    })}
                  </div>
                </>
              )}
            </div>
          )}

          {/* 硬围栏手绘条 / 展开详情 */}
          {hardFenceDrawer}
        </fieldset>
    </div>
  )
}
