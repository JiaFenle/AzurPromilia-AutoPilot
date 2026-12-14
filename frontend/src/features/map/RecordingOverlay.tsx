import { useEffect, useMemo, useState, type RefObject } from 'react'
import L from 'leaflet'
import { useHealth, useRecording, useRecordingCompilePreview } from '@/lib/queries'
import { gapJoins, recordingAllowed, recordingPaths } from '@/lib/recording'
import type { RecordingLocomotion, RecordingPoint, Waypoint, WorldPoint } from '@/lib/types'
import { useUi } from '@/stores/ui'
import { toLatLng } from './crs'
import { headingRotation } from './data'

const UNITS_PER_METER = 3.2768

const LOCO_COLOR: Record<RecordingLocomotion, string> = {
  foot: '#f59e0b',
  mount: '#22c55e',
  air: '#38bdf8',
}

const LOCO_LABEL: Record<RecordingLocomotion, string> = {
  foot: '角色陆行',
  mount: '坐骑陆行',
  air: '飞行',
}

function backendLabel(backend?: string): string {
  if (backend === 'direct_d') return '方案 D'
  if (backend === 'phase_f') return '方案 F'
  if (backend === 'sift') return 'SIFT 兜底'
  return ''
}

function splitRunsByLocomotion(path: RecordingPoint[]): { mode: RecordingLocomotion; pts: RecordingPoint[] }[] {
  const runs: { mode: RecordingLocomotion; pts: RecordingPoint[] }[] = []
  for (const pt of path) {
    const mode: RecordingLocomotion = pt.locomotion === 'foot' || pt.locomotion === 'mount' || pt.locomotion === 'air'
      ? pt.locomotion
      : 'air'
    const last = runs[runs.length - 1]
    if (!last || last.mode !== mode) {
      const seed = last && last.pts.length ? [last.pts[last.pts.length - 1], pt] : [pt]
      runs.push({ mode, pts: seed })
    } else {
      last.pts.push(pt)
    }
  }
  return runs
}

function inferWaypointMode(wp: Waypoint, prevMode: RecordingLocomotion): RecordingLocomotion {
  const actions = wp.actions ?? []
  for (const a of actions) {
    if (a.kind === 'takeoff') return 'air'
    if (a.kind === 'mount') return 'mount'
    if (a.kind === 'dismount') return 'foot'
    if (a.kind === 'land') return 'foot'
  }
  if (wp.ground_arrival) return prevMode === 'mount' ? 'mount' : 'foot'
  return prevMode
}

/** 录制地图覆盖层：实时三态彩色轨迹 + 停录编译预览（含缺口虚线、采集点与战斗电子围栏）。 */
export function RecordingOverlay({ mapRef, mid }: { mapRef: RefObject<L.Map | null>; mid: string }) {
  const health = useHealth()
  const recording = useRecording(false).data
  const trace = recordingAllowed(health.data) && recording?.map_id === mid && recording.status !== 'idle' ? recording : undefined
  const live = trace?.status === 'recording'
  const { preview, config } = useRecordingCompilePreview(trace, mid, !live)
  const rawPaths = useMemo(() => recordingPaths(trace?.points ?? []), [trace?.points])
  const [now, setNow] = useState(Date.now)
  const current = trace?.current

  useEffect(() => {
    if (!current) return
    const timer = window.setTimeout(() => setNow(Date.now()), Math.max(0, current.expires_at_ms - Date.now()) + 1)
    return () => window.clearTimeout(timer)
  }, [current])

  const last = live && current && current.expires_at_ms > Math.max(now, Date.now()) ? current : undefined
  const heading = last?.heading
  const follow = useUi(s => s.followPlayer)

  useEffect(() => {
    const map = mapRef.current
    if (!map) return
    const group = L.layerGroup().addTo(map)
    const toCoords = (pts: WorldPoint[]) => pts.map(p => toLatLng(p.x, p.y))

    if (live) {
      for (const path of rawPaths) {
        for (const run of splitRunsByLocomotion(path)) {
          if (run.pts.length < 2) continue
          L.polyline(toCoords(run.pts), {
            color: LOCO_COLOR[run.mode],
            weight: 4,
            opacity: 0.92,
            smoothFactor: 0,
            interactive: false,
          }).addTo(group)
        }
      }
      const gaps = gapJoins(rawPaths)
      if (gaps.length) {
        L.polyline(gaps.map(toCoords), {
          color: '#bb702b',
          weight: 3.5,
          dashArray: '2 7',
          lineCap: 'round',
        }).bindTooltip('短暂失锁缺口 · 停录编译时将自动桥接', { sticky: true }).addTo(group)
      }
      const start = rawPaths[0]?.[0]
      if (start) {
        const startMode: RecordingLocomotion = start.locomotion ?? 'foot'
        L.circleMarker(toLatLng(start.x, start.y), {
          color: LOCO_COLOR[startMode],
          fillColor: '#ffffff',
          fillOpacity: 1,
          weight: 3,
          radius: 5,
        }).bindTooltip('录制起点').addTo(group)
      }
    } else {
      if (config.showRaw && rawPaths.length) {
        L.polyline(rawPaths.map(toCoords), {
          color: '#78828c',
          opacity: 0.45,
          weight: 2,
          interactive: false,
        }).addTo(group)
      }

      const wps = preview?.route.waypoints ?? []
      if (wps.length >= 2) {
        let mode: RecordingLocomotion = preview?.segments[0]?.mode ?? 'foot'
        for (let i = 1; i < wps.length; i++) {
          const prev = wps[i - 1]
          const curr = wps[i]
          mode = inferWaypointMode(prev, mode)
          if (curr.recording_gap_before) {
            L.polyline([toLatLng(prev.x, prev.y), toLatLng(curr.x, curr.y)], {
              color: '#bb702b',
              weight: 3.5,
              dashArray: '2 7',
              lineCap: 'round',
            }).bindTooltip('自动桥接缺口', { sticky: true }).addTo(group)
          } else {
            L.polyline([toLatLng(prev.x, prev.y), toLatLng(curr.x, curr.y)], {
              color: LOCO_COLOR[mode],
              weight: 4,
              opacity: 0.95,
              smoothFactor: 0,
              interactive: false,
            }).addTo(group)
          }
          mode = inferWaypointMode(curr, mode)
        }
      }

      if (wps.length) {
        const w0 = wps[0]
        L.circleMarker(toLatLng(w0.x, w0.y), {
          color: '#0f766e',
          fillColor: '#ffffff',
          fillOpacity: 1,
          weight: 3,
          radius: 6,
        }).bindTooltip(w0.departure_ref ? `出发锚点 (${w0.departure_ref.kind === 'boss' ? 'Boss' : 'TP'})` : '路线起点').addTo(group)

        for (let i = 1; i < wps.length; i++) {
          const wp = wps[i]
          if (typeof wp.gather_seconds === 'number' && wp.gather_seconds > 0) {
            L.circleMarker(toLatLng(wp.x, wp.y), {
              color: '#10b981',
              fillColor: '#ecfdf5',
              fillOpacity: 0.95,
              weight: 2.5,
              radius: 5,
            }).bindTooltip(`采集点 #${i + 1} · ${wp.gather_seconds.toFixed(1)} 秒`).addTo(group)
          }
        }
      }

      for (const zone of preview?.combat_zones ?? []) {
        const radiusUnits = Math.max(10, zone.fence_radius_m) * UNITS_PER_METER
        L.circle(toLatLng(zone.x, zone.y), {
          radius: radiusUnits,
          color: '#a855f7',
          weight: 2,
          dashArray: '6 4',
          fillColor: '#a855f7',
          fillOpacity: 0.12,
        }).bindTooltip(
          `战斗电子围栏 #${zone.index + 1} · 半径 ${zone.fence_radius_m.toFixed(0)}m · 停留 ${zone.dwell_seconds.toFixed(1)}s${zone.tokens.length ? ` · 技能 ${zone.tokens.slice(0, 6).join('→')}` : ''}`,
          { sticky: true },
        ).addTo(group)
      }
    }

    return () => { group.remove() }
  }, [live, mapRef, rawPaths, preview, config.showRaw])

  useEffect(() => {
    const map = mapRef.current
    if (!last || !map) return
    const loco: RecordingLocomotion = last.locomotion === 'foot' || last.locomotion === 'mount' || last.locomotion === 'air'
      ? last.locomotion
      : 'air'
    const color = LOCO_COLOR[loco]
    const arrow = document.createElement('span')
    const known = typeof heading === 'number' && Number.isFinite(heading)
    arrow.className = 'grid size-7 place-items-center rounded-full border-2 border-white text-base font-bold text-white shadow-md'
    arrow.style.backgroundColor = color
    arrow.textContent = known ? '↑' : '•'
    if (known) arrow.style.transform = `rotate(${headingRotation(heading)}deg)`
    const eng = backendLabel(last.localizer_backend)
    const title = `${LOCO_LABEL[loco]}${eng ? ` (${eng})` : ''}${known ? ` · 朝向 ${heading.toFixed(0)}°` : ''}`
    const marker = L.marker(toLatLng(last.x, last.y), {
      title,
      icon: L.divIcon({ html: arrow, className: 'recording-position', iconSize: [28, 28], iconAnchor: [14, 14] }),
      zIndexOffset: 900,
    }).addTo(map)
    return () => { marker.remove() }
  }, [last, heading, mapRef])

  useEffect(() => {
    if (follow && last) mapRef.current?.panTo(toLatLng(last.x, last.y), { animate: false })
  }, [mapRef, last, follow])

  return null
}
