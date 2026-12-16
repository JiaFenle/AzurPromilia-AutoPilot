import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'
const url = (text) => `data:text/javascript;base64,${Buffer.from(text).toString('base64')}`
const compile = async (file) =>
  ts.transpileModule(await readFile(new URL(file, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  }).outputText
const helperUrl = url(await compile('../src/lib/layer-profiles.ts'))
const { MAP_VIEWS, LAYER_GROUPS, DEFAULT_DISCOVERY_LAYERS, pickDiscoveryLayers, resolveLayers, migrateLayers, mapViewFor } = await import(helperUrl)
let checks = 0
const equal = (actual, expected) => {
  assert.deepEqual(actual, expected)
  checks++
}
for (const page of MAP_VIEWS) {
  const values = resolveLayers(page)
  const expectedCount = Object.keys(values).length
  equal(expectedCount, 31)
  const keys = LAYER_GROUPS[page].flatMap((group) => group.keys)
  equal(new Set(keys).size, expectedCount)
  equal(keys.length, expectedCount)
  equal(
    keys.every((key) => key in values),
    true,
  )
}
equal(pickDiscoveryLayers(undefined), DEFAULT_DISCOVERY_LAYERS)
equal(pickDiscoveryLayers({ weakSignals: true, eggs: false }), { sightings: true, eggs: false, weakSignals: true })
equal(resolveLayers('discoveries').sightings, true)
equal(resolveLayers('discoveries').coverage, false)
equal(resolveLayers('routes').estimated, false)
equal(resolveLayers('routes').planned, true)
equal(resolveLayers('history').visited, false)
equal(resolveLayers('patrol').coverage, true)
equal(mapViewFor('settings', 'routes'), 'routes')
const migrated = migrateLayers({ page: 'history', layers: { eggs: true, names: false } })
equal(migrated.layerProfiles, { history: { eggs: true, names: false } })
equal(resolveLayers('patrol').eggs, true)
equal(migrateLayers(null).layerProfiles, { patrol: {} })
const fakeCreate = url(
  `export const create=()=>creator=>{let state;const get=()=>state;const set=value=>{state={...state,...(typeof value==='function'?value(state):value)}};state=creator(set,get);const hook=fn=>fn(state);hook.getState=get;hook.setState=set;return hook}`,
)
const fakePersist = url(`export const persist=(creator,options)=>{globalThis.__layerPersist=options;return creator}`)
const guard = url(`export const confirmAllRouteLeave=()=>globalThis.__allowLayerLeave!==false;export const useRouteDraft={getState:()=>({saving:globalThis.__allowLayerLeave===false,anyDirty:()=>false,clearAll:()=>{},switchWorkspace:()=>true})}`)
const fakePatrol = url(`export const isTaskActive=()=>false`)
const fakeEngine = url(`export const useEngine={getState:()=>({snapshot:{recording_active:false}})}`)
let source = await compile('../src/stores/ui.ts')
source = source
  .replace(/['"]zustand['"]/g, JSON.stringify(fakeCreate))
  .replace(/['"]zustand\/middleware['"]/g, JSON.stringify(fakePersist))
  .replace(/['"]\.\/routeDraft['"]/g, JSON.stringify(guard))
  .replace(/['"]\.\/engine['"]/g, JSON.stringify(fakeEngine))
  .replace(/['"]@\/lib\/patrol-state['"]/g, JSON.stringify(fakePatrol))
  .replace(/['"]@\/lib\/layer-profiles['"]/g, JSON.stringify(helperUrl))
const { useUi } = await import(url(source))
const state = () => useUi.getState()
state().initLayers({ diagnostics: false, sightings: true, eggs: true })
state().setLayer('coverage', false)
await state().setPage('discoveries')
equal(state().layers.sightings, true)
state().setLayer('eggs', false)
await state().setPage('routes')
equal(state().layers.coverage, false)
state().setLayer('coverage', true)
await state().setPage('settings')
equal(state().layerProfilePage, 'routes')
equal(state().layers.coverage, true)
await state().setPage('patrol')
equal(state().layers.coverage, false)
state().resetPageLayers()
equal(state().layers.coverage, true)
await state().setPage('discoveries')
equal(state().layers.eggs, false)
await state().setPage('routes')
equal(state().layers.coverage, true)
globalThis.__allowLayerLeave = false
await state().setPage('history')
equal(state().page, 'routes')
equal(state().layers.coverage, true)
await state().selectDiscovery('test')
equal(state().page, 'routes')
globalThis.__allowLayerLeave = true
await state().selectDiscovery('test')
equal(state().page, 'discoveries')
equal(state().layers.eggs, false)
const partial = globalThis.__layerPersist.partialize(state())
equal('layers' in partial, false)
equal(partial.layerProfiles.discoveries.eggs, false)
const reloaded = globalThis.__layerPersist.merge(partial, state())
equal(reloaded.layers.eggs, false)
equal(reloaded.layerProfilePage, 'discoveries')
state().applyPreferences({ discovery_layers: { sightings: false, eggs: true, weakSignals: true } })
equal(state().layers.sightings, false)
equal(state().layers.eggs, true)
equal(state().layers.weakSignals, true)
equal(state().layerProfiles.discoveries.weakSignals, true)
delete globalThis.__layerPersist
delete globalThis.__allowLayerLeave
console.log(`页面图层：${checks}项通过（默认、分组、独立开关/恢复、偏好同步、旧缓存与草稿离开保护）`)
