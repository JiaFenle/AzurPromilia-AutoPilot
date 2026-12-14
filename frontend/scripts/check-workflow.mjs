import assert from 'node:assert/strict'
import ts from 'typescript'
import { readFile } from 'node:fs/promises'
async function load(file, imports = {}) {
  const code = await readFile(new URL('../src/' + file + '.ts', import.meta.url), 'utf8')
  const exports = {}
  const js = ts.transpileModule(code, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText
  Function(
    'exports',
    'require',
    js,
  )(exports, (key) => {
    assert.ok(imports[key], key)
    return imports[key]
  })
  return exports
}
const queue = await load('features/workflow/queue')
const { step, sequence, Halt, valid, sleep } = queue
const a = { ...step('wait', ''), repeats: 2, gap: 1 }
const b = { ...step('check', 'm'), enabled: false }
const c = step('gather', 'm')
const plan = { name: '方案', id: '1', steps: [a, b, c] }
assert(valid(JSON.parse(JSON.stringify([plan]))))
assert(!valid([{ ...plan, steps: [a, a] }]))
assert(!valid([{ ...plan, steps: [{ ...a, repeats: 0 }] }]))
const ctl = new AbortController(),
  events = []
const noop = () => {}
let release
const task = sequence(
  plan,
  ctl.signal,
  async (row) => {
    events.push(row.kind)
    if (events.length === 1)
      await new Promise((ok) => {
        release = ok
      })
  },
  noop,
  async (ms) => events.push(ms),
)
assert.deepEqual(events, ['wait'])
c.enabled = false
release()
await task
assert.deepEqual(events, ['wait', 1000, 'wait', 1000, 'gather'])
a.skip = true
assert.equal(
  await sequence(
    plan,
    ctl.signal,
    async () => {
      throw Error('失败')
    },
    noop,
    noop,
  ),
  2,
)
await assert.rejects(
  sequence(
    plan,
    ctl.signal,
    async () => {
      throw new Halt('急停')
    },
    noop,
    noop,
  ),
  Halt,
)
a.skip = false
await assert.rejects(
  sequence(
    plan,
    ctl.signal,
    async () => {
      throw Error('失败')
    },
    noop,
  ),
  /失败/,
)
const waiting = sleep(90000, ctl.signal)
ctl.abort()
await assert.rejects(waiting, { name: 'AbortError' })
console.log('顺序、勾选、重复、间隔、隔离、异常与取消通过')
const refresh = await load('lib/refresh-cycle')
const { executor } = await load('features/workflow/execute', {
  './queue': queue,
  '../../lib/refresh-cycle': refresh,
  '../../lib/patrol-state': await load('lib/patrol-state'),
  '../../lib/egg-thief': await load('lib/egg-thief', { './discovery-utils': await load('lib/discovery-utils') }),
})
const route = { waypoints: [], id: 'r', name: '测试线路' }
const idle = { running: false, enabled: false, paused: false }
const running = { running: true, patrol: { active_plan: { map_id: 'm', run_id: 'live', route_id: 'r' } } }
let frames = [],
  resultId = 'live',
  starts = 0,
  stops = 0,
  status = 'completed'
const cfg = {
  ready: true,
  map_id: 'm',
  categories: [
    {
      items: [
        { key: '巡航航线', value: ['r'] },
        { key: '运行模式', value: '全地图巡航' },
        { key: '扫描方式', value: '航点位巡航' },
      ],
    },
  ],
}
cfg.categories[0].items.push(
  { key: '地图', value: 'm' },
  ...[
    ['校准策略', '大地图+小地图'],
    ['巡航控制方式', '固定镜头 WASD'],
    ['镜头导航方案', '全新方案 B Autopilot（实验）'],
  ].map(([key, value]) => ({ key, value, options: [value] })),
)
const client = {
  engine: {
    snapshot: async () => frames.shift() ?? idle,
    health: async () => ({ readonly: false, simulate: false }),
    maps: async () => [{ id: 'm' }],
    gates: async () => ({ rows: [{ ok: true }] }),
    routes: async () => ({ ok: true, route_store: { routes: [route] } }),
    config: async () => cfg,
    stop: () => {
      throw Error('不得调用全局停止')
    },
  },
  patrol: {
    start: async () => {
      starts++
      frames = [running, { ...running, paused: true }, idle]
      return { ok: true, snapshot: { preparing: true } }
    },
    lastResult: async () => ({ result: { run_id: resultId, finalized: true, outcome: 'success', status: '成功' } }),
  },
  routes: { check: async () => ({ valid: true }) },
  recording: {
    status: async () => ({}),
    start: async () => ({ session_id: 'one' }),
    stop: async (key) => {
      assert.equal(key, 'one')
      stops++
    },
  },
  follow: {
    start: async () => {
      frames = [running, idle]
      return true
    },
  },
  gathering: { read: async () => ({ summary: { total_actions: 1, total_items: 2, unique_items: 1 } }) },
  eggThief: {
    candidates: async () => ({
      cycle_start: refresh.cycleStart(),
      revision: 1,
      items: [{ target_id: 'a', eligible: true, confirmed: true, position: [1, 2], z: 1 }],
    }),
    preview: async () => ({
      map_id: 'felis',
      revision: 1,
      cycle_start: refresh.cycleStart(),
      legs: [{}],
      expires_at: Date.now() + 10000,
      targets: [{ target_id: 'a' }],
      plan_id: 'one',
    }),
    start: async () => ({ egg_thief: { run_id: 'egg' } }),
    status: async () => ({ map_id: 'felis', run_id: 'egg', status, success_count: 1 }),
  },
}

const subscribers = new Set()
const ui = {
  page: 'workflow',
  async setPage(page) {
    ui.page = page
    subscribers.forEach((f) => f(ui))
  },
}
const { visitPatrol, usePatrolStart, usePatrolVisit, patrolVisitProblem } = await load('features/workflow/patrolPage', {
  './queue': queue,
  '../../stores/ui': {
    useUi: {
      getState: () => ui,
      subscribe: (fn) => {
        subscribers.add(fn)
        return () => subscribers.delete(fn)
      },
    },
  },
  react: { useEffect: (f) => f(), useSyncExternalStore: (_, get) => get() },
})
const ctx = {
  mapId: 'm',
  schema: { data: { ...cfg, readonly: false } },
  health: { data: { simulate: false, readonly: false } },
}
const confirmed = step('patrol', 'm')
assert.equal(patrolVisitProblem(confirmed, ctx), '')
assert.match(patrolVisitProblem({ ...confirmed, route: 'other' }, ctx), /指定范围/)
assert.match(patrolVisitProblem({ ...confirmed, forceRounds: 2 }, ctx), /强制循环/)
assert.equal(patrolVisitProblem({ ...confirmed, forceRounds: 2 }, ctx, 2), '')
assert.match(patrolVisitProblem(confirmed, ctx, 0), /无限循环/)
let invoked = 0
const nativeStart = async () => {
  invoked++
  frames = [running, { ...running, paused: true }, idle]
  return { ok: true, snapshot: { preparing: true } }
}
const handoff = async (s, signal, wait) => {
  const task = visitPatrol(s, signal, wait)
  assert.equal(ui.page, 'patrol')
  const before = invoked
  usePatrolStart(nativeStart, true, '')
  assert.equal(invoked, before)
  const click = usePatrolStart(nativeStart, false, patrolVisitProblem(s, ctx))
  if (s.confirmPatrol) {
    assert.equal(invoked, before)
    click()
  }
  usePatrolStart(nativeStart, false, '')
  try {
    return await task
  } finally {
    assert.equal(ui.page, 'workflow')
    assert.equal(usePatrolVisit(), null)
    assert.equal(subscribers.size, 0)
  }
}
const run = executor(
  client,
  new AbortController().signal,
  () => true,
  () => route,
  async () => {},
  handoff,
)
const patrol = step('patrol', 'm')
await run(patrol)
assert.equal(frames.length, 0)
assert.equal(starts, 0)
assert.equal(invoked, 1)
frames = [running]
await assert.rejects(run(patrol), Halt)
await assert.rejects(run({ ...patrol, route: 'other' }), Halt)
assert.equal(starts, 0)
assert.equal(invoked, 1)
await run({ ...patrol, confirmPatrol: true })
assert.equal(invoked, 2)
const choose = visitPatrol({ ...patrol, confirmPatrol: true }, new AbortController().signal, noop, true)
assert(usePatrolVisit().settings)
usePatrolVisit().cancel('已返回工作流')
await assert.rejects(choose, /已返回工作流/)
assert.equal(invoked, 2)
assert.equal(ui.page, 'workflow')
const leave = visitPatrol({ ...patrol, confirmPatrol: true }, new AbortController().signal, noop)
await ui.setPage('settings')
await assert.rejects(leave, /已离开巡航页/)
assert.equal(ui.page, 'settings')
await ui.setPage('workflow')
resultId = 'stale'
await assert.rejects(run(patrol), /结束报告/)
resultId = 'live'
route.farm_profile = {}
await run(step('farm', 'm'))
delete route.farm_profile
route.input_track = {}
await run(step('follow', 'm'))
delete route.input_track
await run(step('check', 'm', 'r'))
await run(step('record', 'm'))
assert.equal(stops, 1)
assert.match(await run(step('gather', 'm')), /2 件/)
assert.match(await run(step('egg', 'felis')), /1 枚/)
status = 'cancelled'
await assert.rejects(run(step('egg', 'felis')), Halt)
console.log('八类步骤、暂停等待、拒绝抢占、旧报告隔离与手动中止通过')

const loop = {
  ...step('loop', ''),
  repeats: 3,
  gap: 2,
  body: [{ ...step('wait', ''), repeats: 2 }, step('gather', 'm'), { ...step('check', 'm'), enabled: false }],
}
const power = { ...step('shutdown', ''), enabled: true, seconds: 15 }
const prog = { ...plan, steps: [loop, power] }
assert(valid([prog]))
assert(valid([{ ...prog, steps: [loop, queue.copyStep(loop)] }]))
assert(!valid([{ ...prog, steps: [power, loop] }]))
assert(!valid([{ ...prog, steps: [{ ...loop, body: [power] }] }]))
assert(!valid([{ ...prog, steps: [loop, { ...power, repeats: 2 }] }]))
assert.equal(queue.insert(prog.steps, step('wait', '')).at(-1), power)
const signal = new AbortController().signal
const trace = [],
  delays = []
let powerCalls = 0
const mockPower = async () => {
  powerCalls++
  trace.push('shutdown')
}
const log = []
await sequence(
  prog,
  signal,
  async (s) => {
    trace.push(s.kind)
    return '完成'
  },
  (...args) => log.push(args),
  async (ms) => delays.push(ms),
  mockPower,
)
assert.deepEqual(trace, [...Array(3).fill(['wait', 'wait', 'gather']).flat(), 'shutdown'])
assert.deepEqual(delays, [2000, 2000, ...Array(15).fill(1000)])
assert.deepEqual(log.at(-1).slice(2, 4), [10, 10])
assert.equal(log[0][4].round, '1/3')
assert.equal(log.at(-2)[4].countdown, 1)
assert.equal(powerCalls, 1)
await assert.rejects(sequence(prog, signal, noop, noop, noop), Halt)
await assert.rejects(
  sequence({ ...prog, steps: [{ ...loop, body: [] }, power] }, signal, noop, noop, noop, mockPower),
  Halt,
)
await assert.rejects(
  sequence(
    { ...prog, steps: [{ ...step('wait', ''), skip: true }, power] },
    signal,
    async () => {
      throw Error('失败')
    },
    noop,
    noop,
    mockPower,
  ),
  /跳过/,
)
for (const timeout of [2000, 1000]) {
  const stop = new AbortController()
  await assert.rejects(
    sequence(
      prog,
      stop.signal,
      noop,
      noop,
      async (ms) => {
        if (ms === timeout) stop.abort()
      },
      mockPower,
    ),
    { name: 'AbortError' },
  )
}
assert.equal(powerCalls, 1)
console.log('循环顺序、组内重复、轮间等待、关机位置、失败保护与倒计时取消通过')
