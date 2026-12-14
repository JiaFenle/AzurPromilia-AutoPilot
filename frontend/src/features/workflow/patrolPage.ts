import { useEffect, useSyncExternalStore } from 'react'
import type { PatrolStartContext } from '../../lib/patrol-state'
import type { Snapshot } from '../../lib/types'
import { useUi } from '../../stores/ui'
import { Halt, type Step } from './queue'

type Start = () => Promise<{ ok: boolean; snapshot?: Snapshot } | undefined>
type Visit = {
  step: Step
  signal: AbortSignal
  settings: boolean
  claimed: boolean
  begin: (start: Start) => void
  cancel: (reason: string) => void
}
let current: Visit | null = null
const listeners = new Set<() => void>()
const subscribe = (notify: () => void) => {
  listeners.add(notify)
  return () => {
    listeners.delete(notify)
  }
}
const get = () => (useUi.getState().page === 'patrol' ? current : null)
function publish(value: Visit | null) {
  current = value
  listeners.forEach((notify) => notify())
}
export function usePatrolVisit() {
  return useSyncExternalStore(subscribe, get)
}

// 只在工作流发起的这次跳转中有效。原巡航按钮仍负责预检、校准、确认和启动。
export async function visitPatrol(
  step: Step,
  signal: AbortSignal,
  wait: (first?: Snapshot) => Promise<string>,
  settings = false,
) {
  signal.throwIfAborted()
  if (current || useUi.getState().page !== 'workflows') throw new Halt('请返回工作流后再启动巡航')
  let resolve!: (value: Snapshot | undefined) => void
  let reject!: (error: Error) => void
  const receipt = new Promise<Snapshot | undefined>((ok, fail) => {
    resolve = ok
    reject = fail
  })
  const visit: Visit = {
    step,
    settings,
    signal,
    claimed: false,
    cancel(reason) {
      visit.claimed = true
      reject(new Halt(reason))
    },
    begin(start) {
      if (current !== visit || visit.claimed || signal.aborted || useUi.getState().page !== 'patrol') return
      visit.claimed = true
      void start().then(
        (result) => {
          if (!result?.ok) visit.cancel('巡航页未确认启动，已取消本次执行')
          else resolve(result.snapshot)
        },
        (error) => visit.cancel(String(error)),
      )
    },
  }
  const abort = () => visit.cancel('已取消巡航')
  const off = useUi.subscribe((state) => {
    if (state.page !== 'patrol' && !visit.claimed) visit.cancel('已离开巡航页')
  })
  signal.addEventListener('abort', abort, { once: true })
  publish(visit)
  const timeout = setTimeout(() => {
    if (!visit.claimed && !step.confirmPatrol) visit.cancel('巡航页未就绪，请先到巡航页检查设置')
  }, 15000)
  try {
    void useUi
      .getState()
      .setPage('patrol')
      .then(() => {
        if (useUi.getState().page !== 'patrol') visit.cancel('无法切换到巡航页')
      }, abort)
    const first = await receipt
    signal.throwIfAborted()
    return await wait(first)
  } finally {
    clearTimeout(timeout)
    signal.removeEventListener('abort', abort)
    off()
    publish(null)
    if (useUi.getState().page === 'patrol') await useUi.getState().setPage('workflows')
  }
}

export function patrolVisitProblem(step: Step, context: PatrolStartContext, forcedRounds?: number) {
  const items = context.schema.data?.categories?.flatMap((c) => c.items) ?? []
  const value = (key: string) => items.find((i) => i.key === key)?.value
  const ids = value('巡航航线')
  if (
    context.health.data?.simulate !== false ||
    context.health.data.readonly !== false ||
    context.schema.data?.readonly !== false
  )
    return '工作流巡航需要可写的真实运行模式'
  if (value('循环完成后自动关机') || (forcedRounds ?? value('巡航循环次数')) === 0)
    return '请关闭自动关机和无限循环后再执行工作流'
  if (!step.confirmPatrol && step.forceRounds && forcedRounds !== step.forceRounds)
    return '当前线路不支持指定的强制循环'
  if (
    (step.map && context.mapId !== step.map) ||
    (step.route && (!Array.isArray(ids) || ids.length !== 1 || ids[0] !== step.route))
  )
    return '当前地图或勾选线路与工作流指定范围不符'
  return ''
}

export function usePatrolStart(start: Start, loading: boolean, problem: string) {
  const visit = usePatrolVisit()
  useEffect(() => {
    if (!visit || visit.claimed || visit.step.confirmPatrol || loading) return
    if (problem) visit.cancel(problem)
    else visit.begin(start)
  }, [visit, start, loading, problem])
  return visit ? () => visit.begin(start) : start
}
