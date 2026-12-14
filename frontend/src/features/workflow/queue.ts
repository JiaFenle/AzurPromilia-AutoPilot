export const names = {
  patrol: '巡航',
  farm: '刷闪',
  follow: '录制跟飞',
  egg: '偷蛋大王',
  check: '线路检查',
  gather: '采集统计',
  wait: '等待',
  record: '手动录制',
  loop: '循环',
  shutdown: '关机',
}
export type Kind = keyof typeof names
export interface Step {
  id: string
  kind: Kind
  enabled: boolean
  repeats: number
  gap: number
  skip: boolean
  map: string
  route: string
  seconds: number
  limit: number
  jump: boolean
  confirmPatrol?: boolean
  forceRounds?: number
  body?: Step[]
}
export interface Plan {
  id: string
  name: string
  steps: Step[]
}
export const id = () => crypto.randomUUID()
export const step = (kind: Kind, map: string, route = ''): Step => ({
  id: id(),
  kind,
  enabled: kind !== 'shutdown',
  repeats: kind === 'loop' ? 2 : 1,
  ...(kind === 'loop' ? { body: [] } : {}),
  gap: 0,
  skip: false,
  map,
  route,
  seconds: kind === 'shutdown' ? 30 : 10,
  limit: 5,
  jump: false,
})
export function copyStep(row: Step): Step {
  return { ...row, id: id(), body: row.body?.map(copyStep) }
}
export function flatten(rows: Step[]): Step[] {
  return rows.flatMap((row) => [row, ...(row.body ?? [])])
}
export function insert(rows: Step[], row: Step, target = ''): Step[] {
  if (target) {
    if (row.kind === 'shutdown' || row.kind === 'loop') return rows
    return rows.map((s) => (s.id === target && s.body ? { ...s, body: [...s.body, row] } : s))
  }
  const tail = rows.findIndex((s) => s.kind === 'shutdown')
  if (tail < 0) return [...rows, row]
  if (row.kind === 'shutdown') return rows
  return [...rows.slice(0, tail), row, rows[tail]]
}
export function valid(plans: unknown): plans is Plan[] {
  const inRange = (n: number, max: number, min = 1) => Number.isInteger(n) && n >= min && n <= max
  const used = new Set<string>()
  function unique(key: string) {
    if (!key || typeof key !== 'string' || used.has(key)) return false
    used.add(key)
    return true
  }
  function rowsValid(rows: Step[], inside: boolean): boolean {
    return (
      Array.isArray(rows) &&
      rows.every(
        (s, i) =>
          s &&
          unique(s.id) &&
          typeof s.kind === 'string' &&
          Object.hasOwn(names, s.kind) &&
          typeof s.map === 'string' &&
          typeof s.route === 'string' &&
          [s.enabled, s.skip, s.jump].every((v) => typeof v === 'boolean') &&
          (s.confirmPatrol === undefined || typeof s.confirmPatrol === 'boolean') &&
          (s.forceRounds === undefined || inRange(s.forceRounds, 999)) &&
          inRange(s.repeats, s.kind === 'loop' ? 999 : 99) &&
          inRange(s.gap, 3600, 0) &&
          inRange(s.limit, 100) &&
          inRange(s.seconds, 86400) &&
          (s.kind === 'loop' ? !inside && !!s.body && rowsValid(s.body, true) : s.body === undefined) &&
          (s.kind !== 'shutdown' ||
            (!inside && i === rows.length - 1 && s.repeats === 1 && !s.skip && !s.gap && inRange(s.seconds, 300, 15))),
      )
    )
  }
  return (
    Array.isArray(plans) &&
    plans.length > 0 &&
    plans.every((p) => p && unique(p.id) && typeof p.name === 'string' && p.name.trim() && rowsValid(p.steps, false))
  )
}

// 无法判定归属、手动中止等情况永远不允许跳过。
export class Halt extends Error {}
export function sleep(ms: number, signal: AbortSignal) {
  signal.throwIfAborted()
  return new Promise<void>((resolve, reject) => {
    function abort() {
      clearTimeout(timer)
      reject(signal.reason)
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort)
      resolve()
    }, ms)
    signal.addEventListener('abort', abort, { once: true })
  })
}
export type Update = (
  message: string,
  row: string,
  index: number,
  total: number,
  detail?: { round?: string; countdown?: number },
) => void
export async function sequence(
  plan: Plan,
  signal: AbortSignal,
  execute: (s: Step) => Promise<string>,
  report: Update,
  delay = sleep,
  shutdown?: () => Promise<void>,
) {
  if (!valid([plan])) throw new Halt('方案参数无效')
  const rows = structuredClone(plan.steps.filter((s) => s.enabled))
  if (!rows.length) throw new Halt('请勾选任务')
  const count = (list: Step[]) => list.reduce((n, row) => n + (row.enabled ? row.repeats : 0), 0)
  let total = 0
  for (const row of rows) {
    if (row.body) {
      const size = count(row.body)
      if (!size) throw new Halt('请在循环内至少启用一项任务')
      total += row.repeats * size
    } else if (row.kind === 'shutdown') {
      if (!total || !shutdown) throw new Halt('关机需在其他任务完成后执行，并在开始前确认')
      total++
    } else total += row.repeats
  }
  let done = 0,
    skipped = 0
  async function run(s: Step, round?: string) {
    const prefix = round ? '循环 ' + round + ' · ' : ''
    for (let i = 1; i <= s.repeats; i++) {
      signal.throwIfAborted()
      report(prefix + names[s.kind] + (s.repeats > 1 ? ' · 第 ' + i + ' 次' : ''), s.id, done, total, { round })
      let message: string
      try {
        message = await execute(s)
      } catch (error) {
        signal.throwIfAborted()
        if (!s.skip || error instanceof Halt) throw error
        skipped++
        message = '已跳过 · ' + String(error)
      }
      signal.throwIfAborted()
      report(message, s.id, ++done, total, { round })
      if (done < total && s.gap) {
        report('间隔 ' + s.gap + ' 秒', s.id, done, total, { round })
        await delay(s.gap * 1000, signal)
      }
    }
  }
  for (const row of rows) {
    signal.throwIfAborted()
    if (row.body) {
      for (let round = 1; round <= row.repeats; round++) {
        const label = round + '/' + row.repeats
        for (const child of row.body) if (child.enabled) await run(child, label)
        if (round < row.repeats && row.gap) {
          report('循环 ' + label + ' · 轮间等待 ' + row.gap + ' 秒', row.id, done, total, { round: label })
          await delay(row.gap * 1000, signal)
        }
      }
    } else if (row.kind === 'shutdown') {
      if (skipped) throw new Halt('有任务失败被跳过，已取消关机')
      for (let left = row.seconds; left > 0; left--) {
        signal.throwIfAborted()
        report('关机倒计时 ' + left + ' 秒', row.id, done, total, { countdown: left })
        await delay(1000, signal)
      }
      signal.throwIfAborted()
      await shutdown!()
      report('已向系统提交关机请求', row.id, ++done, total)
    } else await run(row)
  }
  return skipped
}
