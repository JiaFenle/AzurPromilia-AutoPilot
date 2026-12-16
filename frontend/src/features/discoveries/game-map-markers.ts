import { isFresh, located } from '@/features/map/data'
import { getBearingTrackPose, isValidXY, resolveDiscoveryDisplay } from '@/lib/discovery-utils'
import type { DiscoveryData } from '@/lib/types'
import { type DiscoveryLayerKey } from '@/lib/layer-profiles'
import { discoveryKey, type EvidenceTarget } from './evidence'

export const layerNames: Record<DiscoveryLayerKey, string> = {
  sightings: '特殊奇波发现',
  eggs: '奇波蛋发现',
  weakSignals: '候选弱信号',
}
export type GameMapLayer = DiscoveryLayerKey
export type GameMapVisualStyle = 'special' | 'egg' | 'suspected'
export type Projection = [number, number, number, number, number, number]

export function gameMapPoints(entries: EvidenceTarget[], mapId: string,
  reviews: Record<string, { status: string }>, cycle: number) {
  const drawnSites = { sightings: new Set<string>(), eggs: new Set<string>() }
  return entries.flatMap(({ item, kind, excluded }) => {
    const key = discoveryKey(kind, item)
    if (excluded || item.map_id !== mapId || item.dismissed || !isFresh(item, cycle)
        || reviews[key]?.status === 'false_positive' || reviews[key]?.status === 'captured') return []
    if (kind === 'eggs') {
      if (item.vanished || !located(item)) return []
      const isBoundEgg = Boolean(item.fixed_site_id) || item.position_source === 'user_confirmed_sidecar'
      if (!isBoundEgg) return []
    }
    const resolved = resolveDiscoveryDisplay(item)
    const siteId = resolved.isLocated ? item.fixed_site_id : undefined
    if (siteId) {
      const seen = drawnSites[kind]
      if (seen.has(siteId)) return []
      seen.add(siteId)
    }
    const layer: GameMapLayer = kind === 'eggs' ? 'eggs' : 'sightings'
    const style: GameMapVisualStyle = (resolved.isSuspected || resolved.isUnknownFlash)
      ? 'suspected'
      : kind === 'eggs'
        ? 'egg'
        : 'special'
    const track = item.bearing_track?.at(-1)
    const bearing = item.bearing_deg ?? track?.bearing_deg
    const target = isValidXY(item.position) ? item.position : isValidXY(item.estimated_position) ? item.estimated_position : null
    const origin = (track && getBearingTrackPose(track))
      || (isValidXY(item.player_pose) ? item.player_pose : null)
      || (isValidXY(item.estimated_player_pose) ? item.estimated_player_pose : null)
    const directionOnly = !target && style === 'suspected' && typeof bearing === 'number' && Number.isFinite(bearing)
    const pos = resolved.pos ?? (directionOnly ? origin : null)
    if (!pos) return []
    const baseLabel = style === 'suspected'
      ? (resolved.isUnknownFlash ? '未知闪烁' : '疑似' + (kind === 'eggs' ? '奇波蛋' : '特殊奇波'))
      : (kind === 'eggs' ? '奇波蛋' : '特殊奇波')
    return [{ key, pos, layer, style, item, kind, position: target ?? resolved.pos,
      label: baseLabel + (directionOnly ? ' · 观测点，方向 ' + Math.round(bearing!) + '°' : '')
      + ' · ' + (item.id ?? item.ref), bearing: directionOnly ? bearing : null }]
  })
}

export function gameMapWeakSignals(
  sightings: DiscoveryData | undefined,
  eggs: DiscoveryData | undefined,
  unitsPerMeter = 3.2768,
) {
  const weakList = sightings?.weak_signals ?? []
  if (!weakList.length) return []
  const drawnPositions: [number, number][] = []
  for (const ds of [sightings, eggs]) {
    for (const item of ds?.groups ?? []) {
      const resolved = resolveDiscoveryDisplay(item)
      if (resolved.pos) drawnPositions.push(resolved.pos)
    }
  }
  const skipDist = 12 * (Number.isFinite(unitsPerMeter) && unitsPerMeter > 0 ? unitsPerMeter : 3.2768)
  return weakList.flatMap((ws, index) => {
    const pos = ws.position
    if (!isValidXY(pos)) return []
    if (drawnPositions.some((dp) => Math.hypot(dp[0] - pos[0], dp[1] - pos[1]) <= skipDist)) return []
    const isEgg = ws.label === 'egg'
    const pct = Math.round((ws.confidence ?? 0) * 100)
    const runPart = ws.run_id ? ` · 任务 #${ws.run_id.slice(0, 8)}` : ''
    return [{
      key: `weak:${index}:${pos[0].toFixed(1)},${pos[1].toFixed(1)}`,
      pos,
      isEgg,
      label: `弱信号（${isEgg ? '疑似蛋倾向' : '疑似特殊倾向'} · 置信度 ${pct}%）· 估计 (~${pos[0].toFixed(0)}, ${pos[1].toFixed(0)}) · ${ws.observations} 次${runPart}`,
    }]
  })
}

export function projectGameMapPoints<T extends { pos: [number, number] }>(points: T[], projection: Projection) {
  const [a, b, c, d, e, f] = projection
  return points.flatMap(point => {
    const [wx, wy] = point.pos
    const x = a * wx + b * wy + c
    const y = d * wx + e * wy + f
    if (!Number.isFinite(x) || !Number.isFinite(y) || x <= 0 || y <= 0 || x >= 1 || y >= 1) return []
    return [{ ...point, x, y }]
  })
}

export function gameMapMarkers(points: ReturnType<typeof gameMapPoints>, projection: Projection) {
  return projectGameMapPoints(points, projection)
}

export type GameMapMarker = ReturnType<typeof gameMapMarkers>[number]
export type GameMapWeakSignalMarker = ReturnType<typeof projectGameMapPoints<ReturnType<typeof gameMapWeakSignals>[number]>>[number]

export function placeGameMapCard(x: number, y: number, width: number, height: number,
  cardWidth: number, cardHeight: number) {
  const margin = 8
  const gap = 22
  const above = y - gap - cardHeight
  const below = y + gap
  const top = above >= margin || below + cardHeight > height - margin ? above : below
  return {
    left: Math.max(margin, Math.min(x - cardWidth / 2, width - cardWidth - margin)),
    top: Math.max(margin, Math.min(top, height - cardHeight - margin)),
  }
}
