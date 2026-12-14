import { useRouteDraft } from '@/stores/routeDraft'
import { WaypointNumber } from './WaypointNumber'
import { WaypointActions } from './WaypointActions'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import type { Route, Waypoint } from '@/lib/types'
import { countLoopVerticesOutsideSoftFence } from '@/stores/routeDraft'

type PointPatch = Partial<Pick<Waypoint, 'name' | 'x' | 'y' | 'must_reach' | 'gather_seconds' | 'gather_item' | 'farm_seconds' | 'farm_mode' | 'farm_actions' | 'farm_target' | 'farm_fence_radius_m' | 'farm_idle_leave_s' | 'soft_fence' | 'patrol_loop' | 'patrol_loop_repeats' | 'realtime_astar' | 'sprint_intervals'>>

/** 精致紧凑的航点属性区：基础坐标 + 选项 + 统一动作列表（含起飞/落地/升降/采集/战斗）。 */
export function WaypointProperties({ point, index, route, change }: {
  point: Waypoint; index: number; route: Route
  change: (patch: PointPatch, groupKey?: string) => void
}) {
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
                onCheckedChange={(checked) =>
                  change(
                    checked === true
                      ? (() => {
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
                          return {
                            farm_fence_radius_m: rM,
                            farm_seconds: point.farm_seconds && point.farm_seconds > 0 ? point.farm_seconds : 45,
                            farm_idle_leave_s: point.farm_idle_leave_s && point.farm_idle_leave_s > 0 ? point.farm_idle_leave_s : 8,
                            soft_fence: point.soft_fence && point.soft_fence.length >= 3 ? point.soft_fence : oct,
                            patrol_loop: point.patrol_loop && point.patrol_loop.length >= 2 ? point.patrol_loop : loop,
                            patrol_loop_repeats: point.patrol_loop_repeats ?? route.farm_profile?.patrol_loop_repeats ?? 1,
                          }
                        })()
                      : { farm_fence_radius_m: 0, farm_seconds: 0, farm_idle_leave_s: 0, soft_fence: undefined, patrol_loop: undefined },
                  )
                }
              />
              <span>设为多边形软围栏据点</span>
            </span>
            {((point.farm_fence_radius_m ?? 0) > 0 || (point.soft_fence?.length ?? 0) >= 3) && (
              <span className="font-mono text-[10px] text-amber-600 dark:text-amber-400">
                {point.soft_fence && point.soft_fence.length >= 3 ? `${point.soft_fence.length}点多边形` : `R=${point.farm_fence_radius_m}m`}
              </span>
            )}
          </label>
          {((point.farm_fence_radius_m ?? 0) > 0 || (point.soft_fence?.length ?? 0) >= 3) && (
            <div className="space-y-1.5 pt-0.5">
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
