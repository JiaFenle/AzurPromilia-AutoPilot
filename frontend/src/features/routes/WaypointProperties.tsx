import { useRouteDraft } from '@/stores/routeDraft'
import { WaypointNumber } from './WaypointNumber'
import { WaypointActions } from './WaypointActions'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Segmented } from '@/components/ui/segmented'
import { confirmAction } from '@/lib/dialogs'
import type { MapGeometry, Route, Waypoint } from '@/lib/types'
import { countLoopVerticesOutsideSoftFence } from '@/stores/routeDraft'

type PointPatch = Partial<Pick<Waypoint, 'name' | 'x' | 'y' | 'must_reach' | 'gather_seconds' | 'gather_item' | 'farm_seconds' | 'farm_mode' | 'farm_actions' | 'farm_target' | 'farm_fence_radius_m' | 'farm_idle_leave_s' | 'soft_fence' | 'patrol_loop' | 'patrol_loop_repeats' | 'realtime_astar' | 'sprint_intervals' | 'boss_camp_kills' | 'boss_respawn_s' | 'boss_daily_limit' | 'boss_zone_mode'>>

const BOSS_PROMPT_RANGE_M = 35

function pointToSegmentDist(px: number, py: number, ax: number, ay: number, bx: number, by: number): number {
  const dx = bx - ax
  const dy = by - ay
  const l2 = dx * dx + dy * dy
  if (l2 <= 1e-9) return Math.hypot(px - ax, py - ay)
  const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / l2))
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy))
}

function findNearestBossForZone(
  point: Pick<Waypoint, 'x' | 'y' | 'soft_fence' | 'farm_fence_radius_m'>,
  geometry?: MapGeometry,
  fenceOverride?: [number, number][],
): { name: string; distM: number } | null {
  if (!geometry) return null
  const bosses = [...(geometry.bosses ?? []), ...(geometry.minor_bosses ?? [])]
  if (!bosses.length) return null
  const units = geometry.units_per_meter && geometry.units_per_meter > 0.5 ? geometry.units_per_meter : 3.2768
  const poly = fenceOverride ?? point.soft_fence
  let best: { name: string; distM: number } | null = null
  for (const b of bosses) {
    let minU = Math.hypot(point.x - b.x, point.y - b.y)
    if (poly && poly.length >= 3) {
      for (let i = 0; i < poly.length; i++) {
        const a = poly[i]
        const c = poly[(i + 1) % poly.length]
        minU = Math.min(minU, pointToSegmentDist(b.x, b.y, a[0], a[1], c[0], c[1]))
      }
    } else if ((point.farm_fence_radius_m ?? 0) > 0) {
      minU = Math.max(0, minU - (point.farm_fence_radius_m ?? 0) * units)
    }
    const distM = minU / units
    if (!best || distM < best.distM) {
      best = { name: b.name || 'Boss', distM }
    }
  }
  return best
}

/** 精致紧凑的航点属性区：基础坐标 + 选项 + 统一动作列表（含起飞/落地/升降/采集/战斗）。 */
export function WaypointProperties({ point, index, route, geometry, change }: {
  point: Waypoint; index: number; route: Route; geometry?: MapGeometry
  change: (patch: PointPatch, groupKey?: string) => void
}) {
  const isZone = (point.farm_fence_radius_m ?? 0) > 0 || (point.soft_fence?.length ?? 0) >= 3
  const nearBoss = isZone ? findNearestBossForZone(point, geometry) : null
  const isNearBoss = Boolean(nearBoss && nearBoss.distM <= BOSS_PROMPT_RANGE_M)
  const bossZoneMode: 'auto' | 'boss' | 'normal' =
    point.boss_zone_mode === 'boss' || point.boss_zone_mode === 'normal' ? point.boss_zone_mode : 'auto'
  return (
    <div role="group" aria-label={`航点 ${index + 1} 的属性`} data-waypoint-properties={point.id} className="space-y-1.5 pb-2 pl-9 pr-2">
      <div className="grid grid-cols-[minmax(0,1.15fr)_minmax(0,0.85fr)_minmax(0,0.85fr)_auto] items-end gap-1.5">
        <label className="min-w-0 text-[10px] text-muted-foreground">名称
          <Input
            aria-label="航点名称"
            className="mt-0.5 h-6.5 px-1.5 text-xs"
            value={point.name}
            maxLength={160}
            placeholder="航点名称"
            onFocus={() => useRouteDraft.getState().beginEdit(`name:${point.id}`)}
            onBlur={() => useRouteDraft.getState().endEdit(`name:${point.id}`)}
            onChange={event => change({ name: event.target.value }, `name:${point.id}`)}
          />
        </label>
        {(['x', 'y'] as const).map(key => (
          <label key={key} className="min-w-0 text-[10px] text-muted-foreground">
            {key.toUpperCase()}
            <WaypointNumber pointId={point.id} field={key} value={point[key]} className="mt-0.5 h-6.5 px-1.5 text-xs" />
          </label>
        ))}
        <label
          className="flex h-6.5 shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap text-[11px] text-foreground"
          title="到点后采用小地图圆心 + 固定镜头 WASD 精确微调校准"
        >
          <Checkbox checked={point.must_reach} onCheckedChange={value => change({ must_reach: value === true })} />
          <span>精确到达</span>
        </label>
      </div>
      {route.farm_profile && index > 0 && (
        <div className="space-y-1.5 rounded-lg border border-amber-500/30 bg-amber-500/5 p-2 text-[11px]">
          <label className="flex cursor-pointer items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
              <Checkbox
                checked={(point.farm_fence_radius_m ?? 0) > 0}
                onCheckedChange={(checked) => {
                  if (checked !== true) {
                    change({ farm_fence_radius_m: 0, farm_seconds: 0, farm_idle_leave_s: 0, soft_fence: undefined, patrol_loop: undefined, boss_zone_mode: undefined })
                    return
                  }
                  const rM = 20
                  const units = geometry?.units_per_meter && geometry.units_per_meter > 0.5 ? geometry.units_per_meter : 3.2768
                  const rU = rM * units
                  const oct: [number, number][] = Array.from({ length: 8 }, (_, k) => {
                    const ang = (2 * Math.PI * k) / 8 - Math.PI / 2
                    return [Number((point.x + rU * Math.cos(ang)).toFixed(2)), Number((point.y + rU * Math.sin(ang)).toFixed(2))]
                  })
                  const innerR = rU * 0.6
                  const loop: [number, number][] = Array.from({ length: 8 }, (_, k) => {
                    const ang = (2 * Math.PI * k) / 8 - Math.PI / 2
                    return [Number((point.x + innerR * Math.cos(ang)).toFixed(2)), Number((point.y + innerR * Math.sin(ang)).toFixed(2))]
                  })
                  const nextFence = point.soft_fence && point.soft_fence.length >= 3 ? point.soft_fence : oct
                  change({
                    farm_fence_radius_m: rM,
                    farm_seconds: point.farm_seconds && point.farm_seconds > 0 ? point.farm_seconds : 45,
                    farm_idle_leave_s: point.farm_idle_leave_s && point.farm_idle_leave_s > 0 ? point.farm_idle_leave_s : 8,
                    soft_fence: nextFence,
                    patrol_loop: point.patrol_loop && point.patrol_loop.length >= 2 ? point.patrol_loop : loop,
                    patrol_loop_repeats: point.patrol_loop_repeats ?? route.farm_profile?.patrol_loop_repeats ?? 1,
                  })
                  if (!point.boss_zone_mode) {
                    const nb = findNearestBossForZone({ ...point, farm_fence_radius_m: rM }, geometry, nextFence)
                    if (nb && nb.distM <= BOSS_PROMPT_RANGE_M) {
                      void confirmAction(
                        `该软围栏据点靠近 Boss「${nb.name}」（最近约 ${Math.round(nb.distM)}m）。\n\n`
                        + `• 刷 Boss：启用 Boss 血条、面向锁定、原地等刷新与每日击杀上限。\n`
                        + `• 刷附近普通奇波：关闭 Boss 血条与每日上限判定，保留普通奇波红血条识别（建议将软围栏边缘画在 Boss 仇恨范围外，避免中键误锁 Boss）。`,
                        {
                          title: '检测到软围栏靠近 Boss',
                          confirmText: '刷 Boss',
                          cancelText: '刷附近普通奇波',
                        },
                      ).then((chooseBoss) => {
                        change({ boss_zone_mode: chooseBoss ? 'boss' : 'normal' })
                      })
                    }
                  }
                }}
              />
              <span>设为多边形软围栏据点</span>
            </span>
            {isZone && (
              <span className="font-mono text-[10px] text-amber-600 dark:text-amber-400">
                {point.soft_fence && point.soft_fence.length >= 3 ? `${point.soft_fence.length}点多边形` : `R=${point.farm_fence_radius_m}m`}
              </span>
            )}
          </label>
          {isZone && (
            <div className="space-y-1.5 pt-0.5">
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <span className="inline-flex items-center gap-1 text-[10px] text-muted-foreground">
                  <span>据点目标</span>
                  {isNearBoss && nearBoss && (
                    <span className="rounded bg-amber-500/15 px-1 py-0.5 font-mono text-[9px] text-amber-700 dark:text-amber-300">
                      近 {nearBoss.name} · {Math.round(nearBoss.distM)}m
                    </span>
                  )}
                </span>
                <Segmented
                  aria-label="据点目标模式"
                  className="w-fit [&_button]:h-5.5 [&_button]:px-2 [&_button]:text-[10px]"
                  value={bossZoneMode}
                  options={[
                    { value: 'auto', label: '自动' },
                    { value: 'boss', label: '刷 Boss' },
                    { value: 'normal', label: '刷普通奇波' },
                  ]}
                  onValueChange={(value) => {
                    const next = value === 'boss' || value === 'normal' ? value : undefined
                    change({ boss_zone_mode: next }, `bzm:${point.id}`)
                  }}
                />
              </div>
              {bossZoneMode === 'normal' && isNearBoss && (
                <p className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-700 dark:text-emerald-300">
                  已关闭 Boss 血条与每日上限判定；建议将软围栏边缘画在 Boss 仇恨范围外，避免中键误锁 Boss。
                </p>
              )}
              <div className="grid grid-cols-3 gap-1.5">
                <label className="text-[10px] text-muted-foreground">
                  驻留上限(秒)
                  <Input
                    type="number"
                    min={5}
                    max={180}
                    className="mt-0.5 h-6 px-1.5 font-mono text-xs"
                    value={point.farm_seconds ?? 45}
                    onChange={(e) => change({ farm_seconds: Math.max(5, Math.min(180, Number(e.target.value) || 45)) }, `fsec:${point.id}`)}
                  />
                </label>
                <label className="text-[10px] text-muted-foreground">
                  无怪走(秒)
                  <Input
                    type="number"
                    min={0}
                    max={60}
                    className="mt-0.5 h-6 px-1.5 font-mono text-xs"
                    value={point.farm_idle_leave_s ?? 8}
                    onChange={(e) => change({ farm_idle_leave_s: Math.max(0, Math.min(60, Number(e.target.value) || 0)) }, `fidle:${point.id}`)}
                  />
                </label>
                <label className="text-[10px] text-muted-foreground" title="清完怪后沿 40% 内缩巡逻环线绕圈检查的次数，默认 1 次">
                  巡逻圈数
                  <Input
                    type="number"
                    min={0}
                    max={10}
                    className="mt-0.5 h-6 px-1.5 font-mono text-xs"
                    value={point.patrol_loop_repeats ?? route.farm_profile?.patrol_loop_repeats ?? 1}
                    onChange={(e) => change({ patrol_loop_repeats: Math.max(0, Math.min(10, Math.round(Number(e.target.value) || 0))) }, `frep:${point.id}`)}
                  />
                </label>
              </div>
              {bossZoneMode !== 'normal' && (
                <div className="grid grid-cols-3 gap-1.5 pt-0.5">
                  <label className="text-[10px] text-muted-foreground" title="Boss 据点原地驻守连续击杀次数（普通小怪据点自动忽略，默认 5 次）">
                    Boss击杀次数
                    <Input
                      type="number"
                      min={1}
                      max={20}
                      className="mt-0.5 h-6 px-1.5 font-mono text-xs"
                      value={point.boss_camp_kills ?? 5}
                      onChange={(e) => change({ boss_camp_kills: Math.max(1, Math.min(20, Math.round(Number(e.target.value) || 1))) }, `bck:${point.id}`)}
                    />
                  </label>
                  <label className="text-[10px] text-muted-foreground" title="Boss 击杀后原地等待刷新时长（秒），默认 60 秒；20 秒后若提前检测到 Boss 血条会直接开打">
                    Boss刷新(秒)
                    <Input
                      type="number"
                      min={5}
                      max={600}
                      className="mt-0.5 h-6 px-1.5 font-mono text-xs"
                      value={point.boss_respawn_s ?? 60}
                      onChange={(e) => change({ boss_respawn_s: Math.max(5, Math.min(600, Math.round(Number(e.target.value) || 60))) }, `brsp:${point.id}`)}
                    />
                  </label>
                  <label className="text-[10px] text-muted-foreground" title="该 Boss 每日有效击杀上限（0 表示不限，默认 5 次；阵亡/重试不计次）">
                    每日上限
                    <Input
                      type="number"
                      min={0}
                      max={50}
                      className="mt-0.5 h-6 px-1.5 font-mono text-xs"
                      value={point.boss_daily_limit ?? 5}
                      onChange={(e) => change({ boss_daily_limit: Math.max(0, Math.min(50, Math.round(Number(e.target.value) || 0))) }, `bdl:${point.id}`)}
                    />
                  </label>
                </div>
              )}
              <div className="flex items-center justify-between gap-1 pt-0.5">
                <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-foreground">
                  <Checkbox
                    checked={Boolean(point.realtime_astar ?? route.farm_profile?.realtime_astar)}
                    onCheckedChange={(c) => change({ realtime_astar: c === true })}
                  />
                  <span>本段启用实时 A* 寻路</span>
                </label>
                <button
                  type="button"
                  className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-700 hover:bg-amber-500/20 dark:text-amber-300"
                  onClick={() => {
                    const rM = 20
                    const rU = rM * 3.2768
                    const oct: [number, number][] = Array.from({ length: 8 }, (_, k) => {
                      const ang = (2 * Math.PI * k) / 8 - Math.PI / 2
                      return [Number((point.x + rU * Math.cos(ang)).toFixed(2)), Number((point.y + rU * Math.sin(ang)).toFixed(2))]
                    })
                    const innerR = rU * 0.6
                    const loop: [number, number][] = Array.from({ length: 8 }, (_, k) => {
                      const ang = (2 * Math.PI * k) / 8 - Math.PI / 2
                      return [Number((point.x + innerR * Math.cos(ang)).toFixed(2)), Number((point.y + innerR * Math.sin(ang)).toFixed(2))]
                    })
                    change({
                      farm_fence_radius_m: rM,
                      soft_fence: oct,
                      ...(point.patrol_loop && point.patrol_loop.length >= 2 ? {} : { patrol_loop: loop }),
                    })
                  }}
                >
                  重置软围栏
                </button>
              </div>
              {(() => {
                const outCnt = countLoopVerticesOutsideSoftFence(
                  point.patrol_loop,
                  point.soft_fence,
                  point.patrol_loop_repeats,
                )
                if (outCnt <= 0) return null
                return (
                  <p className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-700 dark:text-amber-300">
                    提示：当前巡逻环有 {outCnt} 个顶点超出软围栏，请手动调整。
                  </p>
                )
              })()}
            </div>
          )}
          {!((point.farm_fence_radius_m ?? 0) > 0 || (point.soft_fence?.length ?? 0) >= 3) && (
            <label className="flex cursor-pointer items-center gap-1.5 pt-0.5 text-[11px] text-muted-foreground">
              <Checkbox
                checked={Boolean(point.realtime_astar ?? route.farm_profile?.realtime_astar)}
                onCheckedChange={(c) => change({ realtime_astar: c === true })}
              />
              <span>到达此途经点时启用实时 A* 寻路</span>
            </label>
          )}
        </div>
      )}
      <WaypointActions route={route} point={point} change={change} />
    </div>
  )
}
