import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useUi } from '@/stores/ui'
import { api } from './api'
import { pickDiscoveryLayers, type DiscoveryLayerFlags } from './layer-profiles'
import { useAppearance, useUiPreferences } from './queries'

const sameDiscoveryLayers = (a: DiscoveryLayerFlags | null, b: DiscoveryLayerFlags) =>
  a !== null && a.sightings === b.sightings && a.eggs === b.eggs && a.weakSignals === b.weakSignals

/** 后端稳定偏好优先于 WebView 的临时缓存；最近路线只接受真实执行回执。 */
export function useUiPreferencesSync() {
  const qc = useQueryClient()
  const query = useUiPreferences()
  const apply = useUi(s => s.applyPreferences)
  const preferencesReady = useUi(s => s.preferencesReady)
  const sightingsOn = useUi(s => s.layers.sightings === true)
  const eggsOn = useUi(s => s.layers.eggs === true)
  const weakSignalsOn = useUi(s => s.layers.weakSignals === true)
  const lastSyncedRef = useRef<DiscoveryLayerFlags | null>(null)
  const hasServerDataRef = useRef(false)

  useEffect(() => {
    if (query.data) {
      hasServerDataRef.current = true
      const serverLayers = pickDiscoveryLayers(query.data.preferences.discovery_layers)
      lastSyncedRef.current = serverLayers
      apply(query.data.preferences)
    } else if (query.isError) {
      useUi.setState({ preferencesReady: true })
    }
  }, [query.data, query.isError, apply])

  useEffect(() => {
    if (!preferencesReady || !hasServerDataRef.current) return
    const next = pickDiscoveryLayers(useUi.getState().layers)
    if (sameDiscoveryLayers(lastSyncedRef.current, next)) return
    lastSyncedRef.current = next
    void api.setUiPreferences({ discovery_layers: next })
      .then((res) => {
        if (res.ok) qc.setQueryData(['ui-preferences'], res)
      })
      .catch(() => {})
  }, [preferencesReady, sightingsOn, eggsOn, weakSignalsOn, qc])
}

/** localStorage 只在首帧作缓存；后端返回后以其设置覆盖。 */
export function useAppearanceSync() {
  const query = useAppearance()
  const { theme, palette, reducedMotion, applyAppearance } = useUi()
  useEffect(() => {
    if (query.data) applyAppearance(query.data.settings)
  }, [query.data, applyAppearance])
  useEffect(() => {
    const systemTheme = window.matchMedia('(prefers-color-scheme: dark)')
    const systemMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
    const apply = () => {
      const root = document.documentElement
      const dark = theme === 'dark' || (theme === 'auto' && systemTheme.matches)
      root.classList.toggle('dark', dark)
      root.dataset.palette = palette
      root.dataset.motion = reducedMotion || systemMotion.matches ? 'reduced' : 'full'
    }
    apply()
    systemTheme.addEventListener('change', apply)
    systemMotion.addEventListener('change', apply)
    return () => {
      systemTheme.removeEventListener('change', apply)
      systemMotion.removeEventListener('change', apply)
    }
  }, [theme, palette, reducedMotion])
}
