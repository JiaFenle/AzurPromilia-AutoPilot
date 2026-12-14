import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'
import ts from 'typescript'

// 运行真实客户端代码，隔离浏览器、网络和游戏。
const requests = []
let failure = false
const receipt = { ok: true, snapshot: { running: true }, recording: { session: 's' } }
async function load(path, globals = {}) {
  const source = await readFile(new URL('../src/' + path + '.ts', import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  })
  const exports = {}
  vm.runInNewContext(outputText, { exports, ...globals }, { filename: path })
  return exports
}

const { api, ApiError } = await load('lib/api', {
  URL,
  URLSearchParams,
  window: { location: { href: 'http://localhost/' } },
  sessionStorage: { getItem: () => null },
  fetch: async (path, init) => {
    requests.push({ path, init })
    return {
      ok: !failure,
      status: failure ? 409 : 200,
      json: async () => (failure ? { ok: false, error: '任务正在运行' } : receipt),
    }
  },
})
const { createProcesses } = await load('features/workflow/processes')
const followed = []
const processes = createProcesses(api, {
  engine: api.command,
  record: (op) =>
    op.action === 'start' ? api.recordingStart(op.mid, op.mode) : api.recordingEnd(op.action, op.session),
  follow: (target) => {
    followed.push(target)
    return Promise.resolve(true)
  },
})
assert.equal(requests.length, 0)
const { patrol, engine, recording, follow } = processes

async function compare(direct, wrapped) {
  const expected = await direct()
  assert.equal(requests.length, 1)
  const original = requests.pop()
  assert.equal(await wrapped(), expected)
  assert.deepEqual(requests, [original])
  requests.length = 0
}
await compare(
  () => api.command('start'),
  () => patrol.start(),
)
await compare(
  () => api.command({ action: 'start', expected_perception: 'p' }),
  () => patrol.start('p'),
)
await compare(
  () => api.command({ action: 'start', forced_rounds: 0 }),
  () => patrol.loop(0),
)
await compare(
  () => api.command({ action: 'start', forced_rounds: 2, expected_perception: 'p' }),
  () => patrol.loop(2, 'p'),
)
await compare(
  () => api.command({ action: 'start', recovery_token: 'r' }),
  () => patrol.recover('r'),
)
for (const action of ['pause', 'resume', 'stop']) await compare(() => api.command(action), engine[action])
await compare(
  () => api.recordingStart('m', '连续跳跃'),
  () => recording.start('m', '连续跳跃'),
)
for (const action of ['stop', 'cancel'])
  await compare(
    () => api.recordingEnd(action, 's'),
    () => recording[action]('s'),
  )

const target = { mid: 'm', route: { id: 'route' }, stillSelected: () => true }
await follow.start(target)
assert.equal(followed.length, 1)
assert.equal(followed[0], target)
assert.equal(requests.length, 0)

// 其余操作直接保留原函数，包括取消信号、可选参数与原返回值。
const bindings = {
  patrol: { runSchedule: 'runScheduleNow', lastResult: 'lastResult' },
  engine: {
    logs: 'logs',
    snapshot: 'snapshot',
    config: 'configSchema',
    routes: 'routes',
    maps: 'maps',
    gates: 'gates',
    health: 'health',
    shutdown: 'workflowShutdown',
    models: 'perceptionModels',
  },
  recording: { status: 'recording', draft: 'recordingDraft', save: 'recordingSaveMacro' },
  eggThief: {
    candidates: 'eggThiefCandidates',
    preview: 'eggThiefPreview',
    start: 'eggThiefStart',
    skip: 'eggThiefSkip',
    status: 'eggThiefStatus',
    results: 'eggThiefResults',
    history: 'eggThiefHistory',
  },
  shiny: {
    plan: 'shinyWorkshopPlan',
    plusPlan: 'shinyPlusPlan',
    history: 'shinyWorkshopHistory',
    status: 'shinyLabStatus',
    startRoute: 'shinyLabStartRoute',
    startMesh: 'shinyLabMeshStart',
    startNoMesh: 'shinyLabNoMeshStart',
  },
  probe: { start: 'shinyLabProbeStart', stop: 'shinyLabProbeStop', selfTest: 'shinyLabSelfTest' },
  routes: {
    generate: 'routeGenerate',
    check: 'routeCheck',
    playbackCheck: 'playbackCheck',
    simulate: 'shinyLabTrackASimulate',
    plan: 'shinyLabTrackBPlan',
  },
  gathering: { read: 'gathering' },
  observation: { read: 'manualObservation' },
}
for (const [group, map] of Object.entries(bindings)) {
  for (const [operation, method] of Object.entries(map)) {
    assert.equal(typeof api[method], 'function')
    assert.equal(processes[group][operation], api[method])
  }
}
failure = true
await assert.rejects(
  patrol.start(),
  (error) => error instanceof ApiError && error.status === 409 && error.message === '任务正在运行',
)
assert.equal(requests.length, 1)
assert.equal(requests[0].path, '/api/engine/start')
console.log('流程封装检查通过')
