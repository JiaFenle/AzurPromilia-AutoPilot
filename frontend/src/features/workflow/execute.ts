import type { ConfigSchema, Route, Snapshot } from '../../lib/types'
import { eggThiefDefaultSelected, eggThiefActive, eggThiefPlanUsable } from '../../lib/egg-thief'
import { cycleStart } from '../../lib/refresh-cycle'
import { isTaskActive, patrolPerceptionState, patrolStartState } from '../../lib/patrol-state'
import type { createProcesses } from './processes'
import { Halt, sleep, type Step } from './queue'

type Processes = ReturnType<typeof createProcesses>
export const busy = (s: Snapshot) =>
  s.phase === '正在停止…' || isTaskActive(s) || s.recording_active || s.shutdown_remaining != null
export const setting = (schema: ConfigSchema, key: string) =>
  schema.categories?.flatMap((c) => c.items).find((i) => i.key === key)?.value

export function selection(schema: ConfigSchema) {
  const value = setting(schema, '巡航航线')
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []
}

export function executor(
  p: Processes,
  signal: AbortSignal,
  ready: () => boolean,
  cached: (mid: string, id: string) => Route | undefined,
  delay = sleep,
  visit?: (step: Step, signal: AbortSignal, wait: (first?: Snapshot) => Promise<string>) => Promise<string>,
) {
  const { engine } = p
  async function idle() {
    const s = await engine.snapshot()
    signal.throwIfAborted()
    if (busy(s) || s.boot_error || !ready()) throw new Halt('引擎忙、未连接或有配置正在写入，已停止队列')
  }
  // 启动返回后，通信异常时不能假设任务已结束，更不能按“跳过”继续。
  async function verified<T>(request: Promise<T>) {
    try {
      return await request
    } catch (e) {
      throw new Halt('无法确认任务状态 · ' + String(e))
    }
  }
  async function patrolDone(mid: string, ids: string[], first?: Snapshot) {
    // 原页负责跨图和多轮切换，按最后观察到的批次核对结果。独立刷闪、跟飞仍固定地图和线路。
    let resultMap = mid
    let run = '',
      missing = 0,
      snapshot = first
    while (true) {
      signal.throwIfAborted()
      const s: Snapshot = snapshot ?? (await verified(engine.snapshot()))
      snapshot = undefined
      const plan = s.patrol?.active_plan
      if (s.recording_active || eggThiefActive(s.egg_thief) || s.shutdown_remaining != null)
        throw new Halt('运行任务已切换')
      if (plan) {
        if (mid && (plan.map_id !== mid || !ids.includes(plan.route_id) || (run && run !== plan.run_id)))
          throw new Halt('巡航批次或地图发生变化')
        resultMap = plan.map_id
        run = plan.run_id
      }
      if (!busy(s)) {
        if (run) {
          const { result } = await verified(p.patrol.lastResult(resultMap))
          if (result?.run_id === run && result.finalized) {
            if (result.outcome === 'success') return '巡航结束 · ' + result.status
            if (result.outcome === 'failure') throw Error(result.reason || '巡航失败')
            throw new Halt(result.reason || '巡航已中止')
          }
        }
        if (++missing >= 10) throw new Halt('未取得匹配的巡航结束报告，请在记录中核对')
      } else missing = 0
      await delay(600, signal)
    }
  }
  return async function execute(s: Step): Promise<string> {
    signal.throwIfAborted()
    if (s.kind === 'wait') {
      await delay(s.seconds * 1000, signal)
      return '已等待 ' + s.seconds + ' 秒'
    }
    if (s.kind === 'patrol') {
      if (!visit) throw new Halt('巡航页未连接')
      if (!s.confirmPatrol) await idle()
      return visit(s, signal, (first) => patrolDone('', [], first))
    }
    if (!s.map) throw Error('请选择地图')
    if (s.kind === 'gather') {
      const { summary } = await p.gathering.read(s.map)
      return (
        '累计采集 ' + summary.total_actions + ' 次 · ' + summary.unique_items + ' 种 · ' + summary.total_items + ' 件'
      )
    }
    if (s.kind === 'check') {
      const route = (await engine.routes(s.map)).route_store?.routes.find((r) => r.id === s.route)
      if (!route) throw Error('请重新选择待检查线路')
      signal.throwIfAborted()
      const result = await p.routes.check(s.map, route)
      if (!result.valid) throw Error(result.issues[0]?.message || '线路检查失败')
      return route.name + ' · 检查通过'
    }
    await idle()
    const health = await engine.health()
    if (health.readonly !== false || health.simulate !== false) throw new Halt('只读或模拟模式不能启动游戏任务')
    if (s.kind === 'egg') {
      if (!['sprout_valley', 'felis'].includes(s.map)) throw Error('偷蛋仅支持新芽山谷和弗利斯城邦')
      const schema = await engine.config()
      if (!schema.ready || schema.readonly) throw new Halt('任务配置未就绪或只读')
      const { items, revision, cycle_start } = await p.eggThief.candidates(s.map, false, signal)
      if (cycle_start !== cycleStart()) throw new Halt('蛋巢刷新周期已变化')
      const ids = items
        .filter(eggThiefDefaultSelected)
        .slice(0, s.limit)
        .map((item) => item.target_id)
      if (!ids.length) return '没有可执行的已确认蛋巢'
      signal.throwIfAborted()
      const plan = await p.eggThief.preview(s.map, ids, false)
      if (
        !eggThiefPlanUsable(plan, s.map, cycleStart()) ||
        String(plan.revision) !== String(revision) ||
        plan.targets.some((t) => !ids.includes(t.target_id))
      )
        throw Error('没有匹配的可执行计划')
      await idle()
      const { egg_thief: start } = await verified(p.eggThief.start(s.map, plan.plan_id))
      while (true) {
        await delay(700, signal)
        const status = await verified(p.eggThief.status(s.map, signal))
        if (!start.run_id || status.run_id !== start.run_id || status.map_id !== s.map) throw new Halt('偷蛋批次已变化')
        if (eggThiefActive(status)) continue
        if (status.status === 'cancelled' || status.status === 'idle') throw new Halt('偷蛋已中止')
        for (let count = 0; busy(await verified(engine.snapshot())); count++) {
          if (count >= 8) throw new Halt('引擎尚未释放，请核对运行状态')
          await delay(500, signal)
        }
        if (status.status !== 'completed' || status.failed_count) throw Error(status.reason || '部分目标失败')
        return '已偷到 ' + status.success_count + ' 枚蛋'
      }
    }
    const config = await engine.config()
    if (!config.ready || config.readonly || config.map_id !== s.map)
      throw new Halt('请先在原页面确认当前地图与运行配置')
    if (s.kind === 'record') {
      await idle()
      const prior = await p.recording.status(signal)
      if (prior.session_id) throw new Halt('请先在线路页处理上一次录制，避免覆盖草稿')
      signal.throwIfAborted()
      const session = await verified(p.recording.start(s.map, s.jump ? '长按跳跃' : '连续跳跃'))
      if (!session.session_id) throw new Halt('未取得录制会话')
      try {
        await delay(s.seconds * 1000, signal)
      } finally {
        await verified(p.recording.stop(session.session_id))
      }
      return '录制已停止，请到线路页复核并保存'
    }
    if (setting(config, '循环完成后自动关机') || (setting(config, '巡航循环次数') ?? 1) !== 1)
      throw new Halt('请先在巡航页关闭自动关机并设为单轮，重复次数由工作流控制')
    const ids = selection(config)
    if (
      !ids.length ||
      (s.route && (ids.length !== 1 || ids[0] !== s.route)) ||
      Object.entries(config.map_route_selections ?? {}).some(([mid, list]) => mid !== s.map && list.length)
    )
      throw new Halt('请在原页面选好本地图线路，清除其他地图的勾选，并核对任务绑定')
    const [library, maps, gates] = await Promise.all([engine.routes(s.map), engine.maps(), engine.gates()])
    const routes = library.route_store?.routes ?? []
    const models = patrolPerceptionState(config).problem ? await engine.models() : undefined
    const snapshot = await engine.snapshot()
    const check = patrolStartState({
      snapshot,
      connected: ready(),
      mapId: s.map,
      flightMode: s.kind === 'follow' ? 'recorded_follow' : 'legacy',
      schema: { data: config },
      health: { data: health },
      maps: { data: maps },
      routes: { data: library },
      gates: { data: gates },
      perceptionModels: { data: models },
      configPending: false,
      mapPending: false,
      commandPending: false,
      conversionProblem: '',
    })
    if (check.problem) throw new Halt(check.problem)
    if (check.calibration?.value !== check.requiredCalibration) throw new Halt('请先在巡航页确认校准策略')
    if (JSON.stringify((await engine.config()).categories) !== JSON.stringify(config.categories))
      throw new Halt('预检期间配置发生变化，已停止队列')
    const selected = ids.map((id) => routes.find((r) => r.id === id))
    if (selected.some((r) => !r)) throw new Halt('已选线路不存在')
    if (s.kind === 'follow') {
      const route = cached(s.map, ids[0])
      if (ids.length !== 1 || !route?.input_track || !selected[0]?.input_track) throw new Halt('请单选已保存的录制线路')
      await idle()
      const ok = await verified(
        p.follow.start({
          mid: s.map,
          route,
          stillSelected: () => !signal.aborted && cached(s.map, route.id) === route,
        }),
      )
      if (!ok) throw new Halt('跟飞已取消')
      return patrolDone(s.map, ids)
    }
    if (selected.some((r) => r?.input_track || !r?.farm_profile))
      throw new Halt('当前选择与任务类型不符，请检查巡航、刷闪或录制线路')
    await idle()
    const result = await verified(p.patrol.start(check.perceptionFingerprint ?? undefined))
    if (!result.ok) throw new Halt(result.error || '启动未确认')
    return patrolDone(s.map, ids, result.snapshot)
  }
}
