/** 每个任务页独立的显示偏好；只影响图层，不改业务数据或统计。 */
export const DISCOVERY_LAYER_KEYS = ['sightings', 'eggs', 'weakSignals'] as const
export type DiscoveryLayerKey = (typeof DISCOVERY_LAYER_KEYS)[number]
export type DiscoveryLayerFlags = Record<DiscoveryLayerKey, boolean>
export const DEFAULT_DISCOVERY_LAYERS: DiscoveryLayerFlags = {
  sightings: true,
  eggs: true,
  weakSignals: false,
}
export function pickDiscoveryLayers(
  layers: Partial<Record<string, boolean>> | undefined,
  fallback: DiscoveryLayerFlags = DEFAULT_DISCOVERY_LAYERS,
): DiscoveryLayerFlags {
  return {
    sightings: typeof layers?.sightings === 'boolean' ? layers.sightings : fallback.sightings,
    eggs: typeof layers?.eggs === 'boolean' ? layers.eggs : fallback.eggs,
    weakSignals: typeof layers?.weakSignals === 'boolean' ? layers.weakSignals : fallback.weakSignals,
  }
}

export const MAP_VIEWS = ['patrol', 'farm', 'discoveries', 'eggthief', 'gathering', 'routes', 'shinylab', 'history'] as const
export type MapViewPage = (typeof MAP_VIEWS)[number]
export type LayerFlags = Record<string, boolean>
export type LayerProfiles = Partial<Record<MapViewPage, LayerFlags>>
export const PAGE_TITLES: Record<MapViewPage, string> = {
  patrol: '巡航',
  farm: '刷闪',
  discoveries: '发现',
  eggthief: '偷蛋大王',
  gathering: '采集',
  routes: '线路',
  shinylab: '刷闪工坊',
  history: '记录',
}
const base: LayerFlags = {
  diagnostics: false,
  bounds: true,
  origin: true,
  grid: false,
  names: false,
  tp: true,
  target: false,
  coverage: false,
  estimated: false,
  estCoverage: false,
  otherRoutes: false,
  visited: false,
  spawns: false,
  planned: false,
  sightings: false,
  eggs: false,
  weakSignals: false,
  officialEggs: false,
  visitedEggs: false,
  colTrees: false,
  colBuild: false,
  colFlower: false,
  colHerb: false,
  colFood: false,
  colBerry: false,
  colOther: false,
  colChest: false,
  colDailyChest: false,
  colCollection: false,
  colPuzzle: false,
  colChallenge: false,
}
const presets: Record<MapViewPage, LayerFlags> = {
  patrol: {
    ...base,
    target: true,
    planned: true,
    coverage: true,
    estimated: true,
    estCoverage: true,
    visited: true,
    spawns: true,
    eggs: true,
    sightings: true,
  },
  farm: {
    ...base,
    target: true,
    planned: true,
    coverage: true,
    estimated: true,
    estCoverage: true,
    visited: true,
    spawns: true,
    eggs: true,
    sightings: true,
  },
  discoveries: { ...base, sightings: true, eggs: true },
  eggthief: { ...base, eggs: true, tp: true },
  gathering: { ...base, planned: true, tp: true },
  routes: { ...base, planned: true, spawns: true, visited: true },
  shinylab: { ...base, planned: true, spawns: true, tp: true, sightings: true },
  history: { ...base, planned: true, coverage: true, estimated: true, estCoverage: true, target: true },
}
export const isMapView = (value: unknown): value is MapViewPage => MAP_VIEWS.some((page) => page === value)
export const mapViewFor = (page: unknown, previous: unknown = 'patrol'): MapViewPage =>
  isMapView(page) ? page : isMapView(previous) ? previous : 'patrol'
export function boolFlags(value: unknown): LayerFlags {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  return Object.fromEntries(Object.entries(value).filter(([, flag]) => typeof flag === 'boolean'))
}
export function cleanProfiles(value: unknown): LayerProfiles {
  if (!value || typeof value !== 'object') return {}
  const record = value as Record<string, unknown>
  return Object.fromEntries(MAP_VIEWS.filter((page) => page in record).map((page) => [page, boolFlags(record[page])]))
}
export const resolveLayers = (
  page: MapViewPage,
  defaults: LayerFlags = {},
  overrides: LayerFlags = {},
): LayerFlags => ({ ...defaults, ...presets[page], ...boolFlags(overrides) })
export function migrateLayers(value: unknown) {
  const state = value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
  const page = mapViewFor(state.page, state.layerProfilePage)
  const profiles = state.layerProfiles ? cleanProfiles(state.layerProfiles) : { [page]: boolFlags(state.layers) }
  return { ...state, layerProfilePage: page, layerProfiles: profiles }
}
export type LayerGroupDef = {
  title: string
  keys: string[]
  collapsible?: boolean
  defaultOpen?: boolean
  bulkToggle?: boolean
}
const evidence: LayerGroupDef = {
  title: '发现与标记',
  keys: ['sightings', 'eggs', 'weakSignals'],
  collapsible: true,
  defaultOpen: true,
}
const kiboPoints: LayerGroupDef = {
  title: '奇波与蛋巢',
  keys: ['spawns', 'visited', 'officialEggs', 'visitedEggs'],
  collapsible: true,
  defaultOpen: true,
}
const flight: LayerGroupDef = {
  title: '航线与飞行',
  keys: ['planned', 'coverage', 'estimated', 'estCoverage', 'otherRoutes', 'diagnostics', 'target'],
  collapsible: true,
  defaultOpen: true,
}
const collectibles: LayerGroupDef = {
  title: '采集材料',
  keys: ['colBerry', 'colHerb', 'colFlower', 'colFood', 'colBuild', 'colTrees', 'colOther'],
  collapsible: true,
  defaultOpen: false,
  bulkToggle: true,
}
const exploration: LayerGroupDef = {
  title: '探索与宝箱',
  keys: ['colChest', 'colDailyChest', 'colCollection', 'colPuzzle', 'colChallenge'],
  collapsible: true,
  defaultOpen: false,
  bulkToggle: true,
}
const shared: LayerGroupDef = {
  title: '地图辅助',
  keys: ['tp', 'names', 'bounds', 'origin', 'grid'],
  collapsible: true,
  defaultOpen: false,
}
export const LAYER_GROUPS: Record<MapViewPage, LayerGroupDef[]> = {
  patrol: [evidence, kiboPoints, flight, collectibles, exploration, shared],
  farm: [evidence, kiboPoints, flight, collectibles, exploration, shared],
  discoveries: [evidence, kiboPoints, { ...flight, defaultOpen: false }, collectibles, exploration, shared],
  eggthief: [evidence, kiboPoints, { ...flight, defaultOpen: false }, collectibles, exploration, shared],
  gathering: [{ ...collectibles, defaultOpen: true }, exploration, { ...flight, title: '采集航线' }, kiboPoints, evidence, shared],
  routes: [{ ...flight, title: '编辑与航线' }, kiboPoints, evidence, collectibles, exploration, shared],
  shinylab: [{ ...flight, title: '刷闪线路' }, kiboPoints, evidence, collectibles, exploration, shared],
  history: [{ ...flight, title: '飞行记录与覆盖' }, evidence, kiboPoints, collectibles, exploration, shared],
}
