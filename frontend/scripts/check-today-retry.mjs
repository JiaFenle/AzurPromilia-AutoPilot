import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/patrol-state.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
})
const p = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
const item = (key, value) => ({ key, value, options: [value] })
const selected = item('巡航航线', [])
const items = [
  item(p.PATROL_STEER_KEY, p.PATROL_CAMERA),
  item(p.PATROL_SCHEME_KEY, p.PATROL_SCHEME_AA),
  item(p.PATROL_CALIBRATION_KEY, p.PATROL_HYBRID),
  item(p.PATROL_BACKGROUND_KEY, false),
  item(p.PATROL_TWO_STAGE_KEY, false),
  item(p.PATROL_RECOVERY_KEY, false),
  item('运行模式', '全地图巡航'),
  item('扫描方式', '航点位巡航'),
  item('地图', 'test'),
  selected,
]
const context = {
  snapshot: {}, connected: true, mapId: 'test', page: 'patrol',
  schema: { data: { ready: true, map_id: 'test', categories: [{ items }] } },
  health: { data: { simulate: false, readonly: false } },
  maps: { data: [{ id: 'test', name: '测试地图' }] },
  routes: { data: { route_store: { routes: [{ id: 'a', waypoints: [] }] } } },
  gates: { data: { rows: [{ name: '环境', ok: true, text: '通过' }] } },
}
const retry = (change = {}) => p.patrolStartState({ ...context, ...change }, {}, true)
assert.match(p.patrolStartState(context).problem, /请先勾选/)
assert.equal(retry().problem, '')
assert.equal(retry().token, p.patrolStartState(context).token)
for (const change of [{ snapshot: { running: true } }, { snapshot: { paused: true } },
  { connected: false }, { page: 'settings' }, { configPending: true }, { commandPending: true }]) {
  assert.notEqual(retry(change).problem, '')
}
selected.value = ['missing']
assert.match(retry().problem, /当前地图/)
selected.value = ['a']
assert.equal(retry().problem, '')
assert.equal(p.patrolStartState(context).problem, '')
console.log('今日重试的空勾选、路线校验和启动条件通过')
