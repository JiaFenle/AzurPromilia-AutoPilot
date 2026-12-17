import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Check,
  CloudUpload,
  Copy,
  Download,
  Ellipsis,
  Eraser,
  Folder,
  FolderUp,
  Footprints,
  LocateFixed,
  MapPin,
  Plus,
  RefreshCw,
  RotateCcw,
  Route as RouteIcon,
  Save,
  Search,
  ShieldAlert,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Upload,
  Wand2,
  X,
  Plane,
  ChevronDown,
  ChevronRight,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Segmented } from '@/components/ui/segmented'
import { Select } from '@/components/ui/select'
import { api } from '@/lib/api'
import { confirmAction } from '@/lib/dialogs'
import { mapController } from '@/features/map/controller'
import { isTaskActive } from '@/lib/patrol-state'
import { useGeometry, useHealth, useRouteFolderManage, useRouteImport, useRoutes, useRouteWrite } from '@/lib/queries'
import type { FarmProfile, HardFencePolygon, Route, RouteDocument } from '@/lib/types'
import { useEngine } from '@/stores/engine'
import {
  confirmRouteLeave,
  copyRoute,
  countLoopVerticesOutsideSoftFence,
  newId,
  useRouteDraft,
  type FenceEditMode,
} from '@/stores/routeDraft'
import { useUi } from '@/stores/ui'
import {
  DEFAULT_FARM_PROFILE,
  defaultFarmProfileWithPrefs,
  FarmProfileEditor,
  saveRotationPrefs,
} from '@/features/routes/FarmProfileEditor'
import { RotationEditorModal } from '@/features/routes/RotationEditorModal'
import { WaypointProperties } from '@/features/routes/WaypointProperties'
import { WaypointTimeline } from '@/features/routes/WaypointTimeline'
import { WaypointTools } from '@/features/routes/WaypointTools'
import { ShinyHistoryPanel } from './ShinyHistoryPanel'

function shortRouteId(id: string): string {
  const s = (id || '').trim()
  return s.length <= 16 ? s : `${s.slice(0, 12)}…`
}

export function ShinyLabPage({
  embedded = false,
}: {
  embedded?: boolean
  onStartRecording?: () => void
} = {}) {
  const mid = useUi((s) => s.mapId)
  const shinyLabTab = useUi((s) => s.shinyLabTab)
  const setShinyLabTab = useUi((s) => s.setShinyLabTab)
  const effectiveTab = embedded ? 'editor' : shinyLabTab
  const routesQ = useRoutes(mid)
  const health = useHealth()
  const geometry = useGeometry(mid)
  const write = useRouteWrite(mid)
  const importer = useRouteImport(mid)
  const [moreOpen, setMoreOpen] = useState(false)
  const [newMenuOpen, setNewMenuOpen] = useState(false)
  const importInputRef = useRef<HTMLInputElement>(null)
  const folderInputRef = useRef<HTMLInputElement>(null)
  const folderManage = useRouteFolderManage(mid)
  const draft = useRouteDraft()
  const snapshot = useEngine((s) => s.snapshot)
  const taskLocked = isTaskActive(snapshot) || snapshot.recording_active === true
  const readonly = health.data?.readonly !== false || routesQ.data?.readonly !== false

  const qc = useQueryClient()
  const catalogQ = useQuery({
    queryKey: ['shiny-workshop-catalog', mid],
    queryFn: () => api.shinyWorkshopCatalog(mid),
    staleTime: 60_000,
  })
  const globalPrefsQ = useQuery({
    queryKey: ['shiny-workshop-global-prefs'],
    queryFn: () => api.shinyWorkshopGlobalPrefs(),
    staleTime: 30_000,
  })
  const saveGlobalPrefsMut = useMutation({
    mutationFn: (body: { force_realtime_astar?: boolean; rotation?: Partial<FarmProfile> }) =>
      api.shinyWorkshopSaveGlobalPrefs(body),
    onSuccess: (res) => {
      if (res?.ok && res.prefs) {
        qc.setQueryData(['shiny-workshop-global-prefs'], res)
      }
    },
  })
  const [rotationModalOpen, setRotationModalOpen] = useState(false)
  const globalForceAstar = globalPrefsQ.data?.prefs?.force_realtime_astar !== false
  const globalRotationProfile = useMemo<FarmProfile>(() => {
    const rot = globalPrefsQ.data?.prefs?.rotation ?? {}
    return {
      ...DEFAULT_FARM_PROFILE,
      ...rot,
      purpose: 'shiny',
      actions: [...(rot.actions ?? DEFAULT_FARM_PROFILE.actions)],
      refresh_keys: [...(rot.refresh_keys ?? DEFAULT_FARM_PROFILE.refresh_keys)],
      smart_mash: rot.smart_mash ?? true,
      smart_mash_chars: [...(rot.smart_mash_chars ?? DEFAULT_FARM_PROFILE.smart_mash_chars ?? [1, 2, 3])],
    }
  }, [globalPrefsQ.data])
  const globalSmartChars = globalRotationProfile.smart_mash_chars?.length
    ? globalRotationProfile.smart_mash_chars
    : [1, 2, 3]
  const globalSkillTag = [
    globalRotationProfile.use_q !== false ? 'Q' : '',
    globalRotationProfile.use_e !== false ? 'E' : '',
    globalRotationProfile.use_r !== false ? 'R' : '',
  ].filter(Boolean).join('/') || '纯平A/重击'
  const globalRotationSummary = globalRotationProfile.smart_mash
    ? `智能滚键盘 · ${globalSmartChars.length === 1 ? `${globalSmartChars[0]}号单人` : `${globalSmartChars.join('/')}轮切`} · ${globalSkillTag}`
    : `普通排轴 · ${globalRotationProfile.actions.length} 步 · ${globalSkillTag}`

  // 切换到独立刷闪工作区草稿槽，避免与普通巡航线路互相覆盖
  useEffect(() => {
    if (useRouteDraft.getState().workspace !== 'shiny') {
      useRouteDraft.getState().switchWorkspace('shiny')
    } else if (!useRouteDraft.getState().route) {
      useRouteDraft.getState().setNewLegMode(true)
    }
    return () => {
      useRouteDraft.getState().setFenceEditMode('none')
      useRouteDraft.getState().setSpawnPickMode(false)
    }
  }, [])

  const allRoutes = useMemo(() => routesQ.data?.route_store?.routes ?? [], [routesQ.data])
  const shinyLibrary = useMemo(
    () =>
      allRoutes
        .filter((r) => Boolean(r.farm_profile))
        .sort((a, b) => (a.name || a.id).localeCompare(b.name || b.id, 'zh-CN', { numeric: true })),
    [allRoutes],
  )

  const route = draft.route
  const busy = draft.saving || write.isPending || taskLocked

  const [folderFilter, setFolderFilter] = useState<string>('__all__')
  const [folderMenuOpen, setFolderMenuOpen] = useState(false)
  const [newFolderOpen, setNewFolderOpen] = useState(false)
  const [newFolderInput, setNewFolderInput] = useState('')

  const folders = useMemo(() => {
    const out: string[] = []
    const seen = new Set<string>()
    for (const f of routesQ.data?.route_store?.folders ?? []) {
      const c = f.trim()
      if (c && !seen.has(c)) {
        seen.add(c)
        out.push(c)
      }
    }
    for (const r of shinyLibrary) {
      const c = (r.folder || '').trim()
      if (c && !seen.has(c)) {
        seen.add(c)
        out.push(c)
      }
    }
    if (route?.folder && route.folder.trim() && !seen.has(route.folder.trim())) {
      out.push(route.folder.trim())
    }
    return out
  }, [routesQ.data, shinyLibrary, route?.folder])

  const effectiveFolderFilter =
    folderFilter === '__all__' || folderFilter === '__default__' || folders.includes(folderFilter)
      ? folderFilter
      : '__all__'

  const filteredShinyLibrary = useMemo(() => {
    if (effectiveFolderFilter === '__all__') return shinyLibrary
    if (effectiveFolderFilter === '__default__') {
      return shinyLibrary.filter((r) => !(r.folder || '').trim())
    }
    return shinyLibrary.filter((r) => (r.folder || '').trim() === effectiveFolderFilter)
  }, [shinyLibrary, effectiveFolderFilter])

  // 自动载入当前地图第一条刷闪线路
  useEffect(() => {
    if (draft.workspace !== 'shiny') return
    if (route && route.farm_profile && (draft.dirty || shinyLibrary.some((r) => r.id === route.id))) return
    if (shinyLibrary.length > 0) {
      draft.install(shinyLibrary[0])
    } else if (route && !route.farm_profile) {
      draft.clear()
    }
  }, [mid, shinyLibrary, route, draft])

  const [message, setMessage] = useState('')
  const [messageTone, setMessageTone] = useState<'info' | 'error'>('info')
  const [plannerOpen, setPlannerOpen] = useState(false)
  const [speciesSearch, setSpeciesSearch] = useState('')
  const [selectedSpecies, setSelectedSpecies] = useState<string[]>([])
  const [planRepeats, setPlanRepeats] = useState(1)
  const [planBusy, setPlanBusy] = useState(false)

  const [smartFillOpen, setSmartFillOpen] = useState(false)
  const [smartFillBusy, setSmartFillBusy] = useState(false)
  const [hardFenceBusy, setHardFenceBusy] = useState(false)
  const [hardFencePanelOpen, setHardFencePanelOpen] = useState(false)

  const speciesList = useMemo(() => {
    const all = catalogQ.data?.species ?? []
    const q = speciesSearch.trim().toLowerCase()
    if (!q) return all
    return all.filter((s) => s.name.toLowerCase().includes(q) || s.species_id.toLowerCase().includes(q))
  }, [catalogQ.data?.species, speciesSearch])

  const nav2dAvailable = catalogQ.data?.nav2d_available === true
  const meshAvailable = catalogQ.data?.mesh_available === true
  const canAutoGenerateHardFences = nav2dAvailable || meshAvailable
  const hardFences: HardFencePolygon[] = route?.farm_profile?.hard_fences ?? []

  const choose = async (id: string) => {
    if (busy) return
    const target = shinyLibrary.find((r) => r.id === id)
    if (target && (await confirmRouteLeave())) {
      draft.install(target)
      draft.setFenceEditMode('none')
      setMessage('')
    }
  }

  const createBlankShiny = async () => {
    if (busy) return
    if (!(await confirmRouteLeave())) return
    const next: Route = {
      id: newId('shiny'),
      name: '新建刷闪线路',
      actions_version: 1,
      waypoints: [],
      farm_profile: {
        ...defaultFarmProfileWithPrefs(),
        purpose: 'shiny',
        hard_fences: [],
        patrol_loop_inset: 0.4,
        patrol_loop_repeats: 1,
        realtime_astar: true,
      },
    }
    draft.install(next, true)
    draft.setNewLegMode(true)
    draft.setMapTool('edit')
    draft.setFenceEditMode('none')
    setNewMenuOpen(false)
    setMessageTone('info')
    setMessage('已新建空白刷闪线路：先设第 1 点为 TP，后续点勾选多边形软围栏即可拖拽编辑。')
  }

  const duplicateCurrentShiny = async () => {
    if (busy) return
    const original = useRouteDraft.getState().route
    if (!original) return
    if (!(await confirmRouteLeave())) return
    const next: Route = {
      ...copyRoute(original),
      id: newId('shiny'),
      name: `${original.name} · 副本`,
    }
    draft.install(next, true)
    draft.setFenceEditMode('none')
    setNewMenuOpen(false)
    setMessageTone('info')
    setMessage('已复制当前刷闪线路草稿，尚未保存。')
  }

  const routeDocVersion = (r: Route) =>
    r.recorded_vertical != null ? 3 : r.actions_version === 1 || r.recorded_edit != null ? 2 : 1

  const uploadToRouteHub = async () => {
    if (busy || !draft.commitNumeric()) return
    const current = useRouteDraft.getState().route
    if (!current || current.waypoints.length < 2) return
    draft.setSaving(true)
    setMessageTone('info')
    setMessage('正在校验刷闪线路并跳转线路库…')
    let checkedRoute: Route | null = null
    let doc: RouteDocument | null = null
    try {
      const version = routeDocVersion(current)
      const checked = await importer.mutateAsync({ schema_version: version, map_id: mid, route: current })
      checkedRoute = checked.route
      doc = { schema_version: version, map_id: mid, route: checked.route }
    } catch (error) {
      setMessageTone('error')
      setMessage(`准备上传失败：${error instanceof Error ? error.message : '未知错误'}`)
      draft.setSaving(false)
      return
    }
    draft.setSaving(false)
    setMoreOpen(false)
    useUi.getState().setRouteHubIntent({
      action: 'upload',
      mapId: mid,
      route: checkedRoute,
      document: doc,
      filename: `shiny-route-${current.id}.json`,
      routeKind: 'shiny',
    })
    await useUi.getState().setPage('routehub')
  }

  const exportShinyFile = async () => {
    if (busy || !draft.commitNumeric()) return
    const current = useRouteDraft.getState().route
    if (!current || current.waypoints.length < 2) return
    draft.setSaving(true)
    try {
      const version = routeDocVersion(current)
      const checked = await importer.mutateAsync({ schema_version: version, map_id: mid, route: current })
      const doc: RouteDocument = { schema_version: version, map_id: mid, route: checked.route }
      const blob = new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      Object.assign(document.createElement('a'), { href: url, download: `shiny-route-${current.id}.json` }).click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      setMessageTone('info')
      setMessage('当前刷闪线路已校验并导出。')
      setMoreOpen(false)
    } catch (error) {
      setMessageTone('error')
      setMessage(`导出失败：${error instanceof Error ? error.message : '未知错误'}`)
    } finally {
      draft.setSaving(false)
    }
  }

  const importShinyFile = async (selected?: File) => {
    if (!selected || busy) return
    try {
      const raw = JSON.parse(await selected.text())
      const normalizedDoc = raw && typeof raw === 'object' && 'route' in raw ? raw : { schema_version: 2, map_id: mid, route: raw }
      const checked = await importer.mutateAsync(normalizedDoc)
      const imported: Route = checked.route.farm_profile
        ? checked.route
        : { ...checked.route, farm_profile: { ...defaultFarmProfileWithPrefs(), purpose: 'shiny' } }
      draft.install(imported, true)
      setMessageTone('info')
      setMessage('已导入刷闪线路草稿，确认后点击「保存」写入线路库。')
      setMoreOpen(false)
    } catch (error) {
      setMessageTone('error')
      setMessage(`导入失败：${error instanceof Error ? error.message : '文件格式无效'}`)
    } finally {
      if (importInputRef.current) importInputRef.current.value = ''
    }
  }

  const saveRoute = async () => {
    if (busy || !route) return
    if (!draft.commitNumeric()) return
    const current = useRouteDraft.getState().route
    if (!current || current.waypoints.length < 2) {
      setMessageTone('error')
      setMessage('至少需要 2 个节点（出发点 + 至少 1 个刷闪点）才能保存。')
      return
    }
    draft.setSaving(true)
    setMessage('')
    try {
      await write.mutateAsync({ action: 'save', route: current })
      const refreshed = await routesQ.refetch()
      const saved = refreshed.data?.route_store?.routes?.find((r) => r.id === current.id)
      if (saved) draft.install(saved, false)
      setMessageTone('info')
      setMessage('刷闪线路已保存。')
    } catch (err) {
      setMessageTone('error')
      setMessage(err instanceof Error ? err.message : '保存失败')
    } finally {
      draft.setSaving(false)
    }
  }

  const importShinyFolderFiles = async (selectedList: FileList | null) => {
    if (!selectedList || selectedList.length === 0 || busy || readonly) return
    const jsonFiles = Array.from(selectedList).filter((f) => f.name.toLowerCase().endsWith('.json'))
    if (jsonFiles.length === 0) {
      setMessageTone('error')
      setMessage('所选文件夹中没有找到 .json 路线文件。')
      if (folderInputRef.current) folderInputRef.current.value = ''
      return
    }
    draft.setSaving(true)
    setMessageTone('info')
    setMessage(`正在导入文件夹（${jsonFiles.length} 个 JSON 文件）…`)
    try {
      const firstRel = (jsonFiles[0] as File & { webkitRelativePath?: string }).webkitRelativePath || ''
      const rawDirName = firstRel.includes('/') ? firstRel.split('/')[0] : '导入文件夹'
      const baseFolder = rawDirName.replace(/[\x00-\x1f\x7f]/g, '').trim().slice(0, 52) || '导入文件夹'
      const usedIds = new Set(allRoutes.map((r) => r.id))
      const existingFolders = new Set(folders)
      let folderName = baseFolder
      let idx = 2
      while (existingFolders.has(folderName)) {
        folderName = `${baseFolder} (${idx})`.slice(0, 60)
        idx += 1
      }
      let importedCount = 0
      let failedCount = 0
      let lastImported: Route | null = null
      for (const f of jsonFiles) {
        try {
          if (f.size > 4 * 1024 * 1024) {
            failedCount += 1
            continue
          }
          const raw = JSON.parse(await f.text())
          const normalizedDoc = raw && typeof raw === 'object' && 'route' in raw ? raw : { schema_version: 2, map_id: mid, route: raw }
          const checked = await importer.mutateAsync(normalizedDoc)
          const baseRoute: Route = checked.route.farm_profile
            ? checked.route
            : { ...checked.route, farm_profile: { ...defaultFarmProfileWithPrefs(), purpose: 'shiny' } }
          let rid = baseRoute.id
          if (!rid || usedIds.has(rid)) rid = newId('shiny')
          usedIds.add(rid)
          const toSave: Route = { ...baseRoute, id: rid, folder: folderName }
          delete toSave.is_default
          await write.mutateAsync({ action: 'save', route: toSave })
          importedCount += 1
          lastImported = toSave
        } catch {
          failedCount += 1
        }
      }
      const refreshed = await routesQ.refetch()
      if (importedCount > 0) {
        setFolderFilter(folderName)
        const saved = lastImported
          ? refreshed.data?.route_store?.routes?.find((r) => r.id === lastImported!.id)
          : undefined
        if (saved) draft.install(saved, false)
        setMessageTone('info')
        setMessage(
          failedCount > 0
            ? `已导入 ${importedCount} 条刷闪线路到「${folderName}」（${failedCount} 个文件跳过）。`
            : `已导入 ${importedCount} 条刷闪线路到「${folderName}」。`,
        )
        setMoreOpen(false)
      } else {
        setMessageTone('error')
        setMessage('文件夹中的 JSON 文件均无法导入，请检查格式。')
      }
    } catch (error) {
      setMessageTone('error')
      setMessage(`导入文件夹失败：${error instanceof Error ? error.message : '未知错误'}`)
    } finally {
      draft.setSaving(false)
      if (folderInputRef.current) folderInputRef.current.value = ''
    }
  }

  const resetShinyRoute = async (rid: string | null) => {
    if (busy || readonly) return
    const msg = rid
      ? '确认重置当前默认刷闪线路为出厂状态？当前工作台草稿将被替换。'
      : '确认恢复当前地图的全部出厂线路（含默认刷闪与巡航线路）？自定义线路会保留。'
    if (!(await confirmAction(msg))) return
    draft.setSaving(true)
    setMessage('')
    try {
      const res = await write.mutateAsync({ action: 'reset', rid })
      const refreshed = await routesQ.refetch()
      const routes = refreshed.data?.route_store?.routes ?? res.route_store?.routes ?? []
      const next = (rid ? routes.find((r) => r.id === rid) : null) ?? routes.find((r) => Boolean(r.farm_profile))
      if (next) draft.install(next, false)
      else draft.clear()
      setMessageTone('info')
      setMessage(rid ? '已重置该默认刷闪线路。' : '已恢复当前地图全部出厂线路。')
      setMoreOpen(false)
    } catch (err) {
      setMessageTone('error')
      setMessage(err instanceof Error ? err.message : '恢复失败')
    } finally {
      draft.setSaving(false)
    }
  }

  const deleteRoute = async () => {
    if (busy || readonly || !route) return
    const deleteMsg = route.is_default
      ? `确定删除默认刷闪线路「${route.name}」？删除后可在「更多 → 恢复全部出厂线路」中一键找回。`
      : `确认删除刷闪线路「${route.name}」？`
    if (!(await confirmAction(deleteMsg))) return
    draft.setSaving(true)
    try {
      await write.mutateAsync({ action: 'delete', rid: route.id })
      draft.clear()
      await routesQ.refetch()
      setMessageTone('info')
      setMessage(route.is_default ? '已删除该默认刷闪线路（可在「更多 → 恢复全部出厂线路」找回）。' : '已删除该刷闪线路。')
    } catch (err) {
      setMessageTone('error')
      setMessage(err instanceof Error ? err.message : '删除失败')
    } finally {
      draft.setSaving(false)
    }
  }

  const applyPlannedRoute = (
    res: { ok: boolean; error?: string; nav2d_used?: boolean; mesh_used?: boolean; route?: Route; zone_count?: number; waypoint_count?: number },
    sourceLabel: string,
  ) => {
    if (!res.ok || !res.route) {
      setMessageTone('error')
      setMessage(res.error || '自动生线失败')
      return
    }
    const basePrefs = defaultFarmProfileWithPrefs()
    const plannedRoute: Route = {
      ...res.route,
      farm_profile: {
        ...(res.route.farm_profile ?? basePrefs),
        ...basePrefs,
        hard_fences: res.route.farm_profile?.hard_fences ?? [],
        patrol_loop_inset: res.route.farm_profile?.patrol_loop_inset ?? 0.4,
        patrol_loop_repeats: res.route.farm_profile?.patrol_loop_repeats ?? planRepeats,
        realtime_astar: res.route.farm_profile?.realtime_astar ?? true,
      },
    }
    draft.install(plannedRoute, true)
    draft.setNewLegMode(true)
    draft.setMapTool('edit')
    draft.setFenceEditMode('soft_fence')
    draft.setSpawnPickMode(false)
    setPlannerOpen(false)
    const navLabel = res.nav2d_used
      ? '2D 5状态导航图'
      : res.mesh_used
        ? '3D Mesh 导航'
        : '2D 路网 A*'
    setMessageTone('info')
    setMessage(
      `已按${sourceLabel}生成 ${res.zone_count ?? 0} 个软围栏据点（共 ${res.waypoint_count ?? 0} 点 · ${navLabel}），可直接微调、删点或保存。`,
    )
    const firstWp = res.route.waypoints[1] ?? res.route.waypoints[0]
    if (firstWp) mapController.flyTo(firstWp.x, firstWp.y)
  }

  const runAutoPlan = async () => {
    if (busy || planBusy || selectedSpecies.length === 0) return
    if (!(await confirmRouteLeave())) return
    setPlanBusy(true)
    setMessageTone('info')
    setMessage('正在按所选奇波执行 A* 自动生线并计算 40% 内缩巡逻环线…')
    try {
      const res = await api.shinyWorkshopPlan({
        map_id: mid,
        species: selectedSpecies,
        hard_fences: hardFences,
        patrol_loop_repeats: planRepeats,
        realtime_astar: true,
      })
      applyPlannedRoute(res, '所选物种')
    } catch (err) {
      setMessageTone('error')
      setMessage(err instanceof Error ? err.message : '自动生线失败')
    } finally {
      setPlanBusy(false)
    }
  }

  const handleSpawnPickButton = async () => {
    if (busy || planBusy) return
    if (!draft.spawnPickMode) {
      draft.clearPickedSpawns()
      draft.setSpawnPickMode(true)
      setMessageTone('info')
      setMessage('地图选点已开启：请在左侧地图上直接点击要刷的奇波刷新点（可多选），选完后再点「确认选点生成」。')
      return
    }
    const picked = useRouteDraft.getState().pickedSpawns
    if (picked.length === 0) {
      draft.setSpawnPickMode(false)
      setMessageTone('info')
      setMessage('已退出地图选点模式。')
      return
    }
    if (!(await confirmRouteLeave())) return
    setPlanBusy(true)
    setMessageTone('info')
    setMessage(`正在按已选 ${picked.length} 个奇波刷新点执行 A* 自动生线…`)
    try {
      const res = await api.shinyWorkshopPlan({
        map_id: mid,
        selected_points: picked.map((p) => ({ x: p.x, y: p.y, name: p.name, species: p.species })),
        hard_fences: hardFences,
        patrol_loop_repeats: planRepeats,
        realtime_astar: true,
      })
      applyPlannedRoute(res, `自选 ${picked.length} 个刷新点`)
    } catch (err) {
      setMessageTone('error')
      setMessage(err instanceof Error ? err.message : '按选点生线失败')
    } finally {
      setPlanBusy(false)
    }
  }

  const generateHardFencesAuto = async () => {
    if (busy || hardFenceBusy || !route || route.waypoints.length === 0) return
    setHardFenceBusy(true)
    setMessageTone('info')
    setMessage('正在按 2D 5状态导航图提取线路周边障碍物并抽稀生成硬围栏…')
    try {
      const res = await api.shinyWorkshopGenerateHardFences({
        map_id: mid,
        waypoints: route.waypoints,
        buffer_m: 140,
      })
      if (!res.ok) {
        setMessageTone('error')
        setMessage(res.error || '生成硬围栏失败')
      } else {
        const nextFences = res.hard_fences ?? []
        draft.edit((r) => {
          if (!r.farm_profile) return
          const existingManual = (r.farm_profile.hard_fences ?? []).filter(
            (f) => f.source !== 'mesh' && f.source !== 'nav2d',
          )
          r.farm_profile.hard_fences = [...existingManual, ...nextFences]
        })
        draft.setFenceEditMode('hard_fence')
        setHardFencePanelOpen(true)
        const srcText = res.source === 'nav2d' ? '2D 5状态导航图' : '3D Mesh'
        setMessageTone('info')
        setMessage(`已按${srcText}一键生成 ${nextFences.length} 块可编辑硬围栏（原有手绘硬围栏已保留）。`)
      }
    } catch (err) {
      setMessageTone('error')
      setMessage(err instanceof Error ? err.message : '生成硬围栏失败')
    } finally {
      setHardFenceBusy(false)
    }
  }

  const finishDrawingHardFence = () => {
    const pts = useRouteDraft.getState().drawingHardFence
    if (!route || pts.length < 3) {
      setMessageTone('error')
      setMessage('硬围栏多边形至少需要在地图上点选 3 个顶点。')
      return
    }
    const id = `hf-${Date.now().toString(36)}`
    draft.edit((r) => {
      if (!r.farm_profile) return
      const list = r.farm_profile.hard_fences ?? []
      r.farm_profile.hard_fences = [
        ...list,
        {
          id,
          name: `硬围栏 ${list.length + 1}`,
          source: 'manual',
          points: pts.map((p) => [Number(p[0].toFixed(2)), Number(p[1].toFixed(2))]),
        },
      ]
    })
    draft.setDrawingHardFence([])
    draft.setActiveHardFenceId(id)
    setMessageTone('info')
    setMessage('已添加新硬围栏，可继续拖动顶点微调。')
  }

  const selectedIndex = route?.waypoints.findIndex((p) => p.id === draft.selected) ?? -1
  const point = selectedIndex >= 0 && route ? route.waypoints[selectedIndex] : null
  const activeHardFence = hardFences.find((hf) => hf.id === draft.activeHardFenceId) ?? null
  const selVertex = draft.selectedFenceVertex

  const activeDockMode: 'browse' | 'waypoint' | 'soft_fence' | 'patrol_loop' | 'hard_fence' =
    draft.fenceEditMode !== 'none'
      ? draft.fenceEditMode
      : draft.mapEditing
        ? 'waypoint'
        : 'browse'

  const setDockMode = (mode: string) => {
    if (mode === 'browse') {
      draft.setFenceEditMode('none')
      draft.setMapTool('browse')
    } else if (mode === 'waypoint') {
      draft.setFenceEditMode('none')
      draft.setMapTool('edit')
    } else {
      draft.setMapTool('browse')
      draft.setFenceEditMode(mode as FenceEditMode)
    }
  }

  // 根据当前底部模式计算状态提示、定位与删除行为
  const dockInfo = (() => {
    if (activeDockMode === 'soft_fence') {
      const targetWp =
        selVertex?.kind === 'soft_fence'
          ? route?.waypoints.find((w) => w.id === selVertex.ownerId) ?? point
          : point
      const softPts = targetWp?.soft_fence
      const canDelVertex =
        selVertex?.kind === 'soft_fence' &&
        !!targetWp &&
        selVertex.ownerId === targetWp.id &&
        Array.isArray(softPts) &&
        softPts.length > 3 &&
        selVertex.index >= 0 &&
        selVertex.index < softPts.length
      const hasSoft =
        !!targetWp &&
        ((targetWp.soft_fence?.length ?? 0) >= 3 ||
          (targetWp.farm_fence_radius_m ?? 0) > 0 ||
          (targetWp.farm_seconds ?? 0) > 0)
      return {
        hint: canDelVertex
          ? `软围栏顶点 #${selVertex!.index + 1}`
          : hasSoft
            ? `已选软围栏 · ${targetWp!.name || `#${selectedIndex + 1}`}`
            : '点围栏选中 · 拖顶点调整',
        deleteLabel: canDelVertex ? '删顶点' : '删围栏',
        canDelete: canDelVertex || hasSoft,
        onDelete: () => {
          if (!targetWp) return
          if (canDelVertex && softPts) {
            const nextSoft = softPts.filter((_, i) => i !== selVertex!.index)
            draft.setSelectedFenceVertex(null)
            draft.edit((r) => {
              const t = r.waypoints.find((w) => w.id === targetWp.id)
              if (t) t.soft_fence = nextSoft
            })
          } else if (hasSoft) {
            draft.setSelectedFenceVertex(null)
            draft.edit((r) => {
              const t = r.waypoints.find((w) => w.id === targetWp.id)
              if (!t) return
              delete t.soft_fence
              delete t.patrol_loop
              t.farm_fence_radius_m = 0
              t.farm_seconds = 0
            })
          }
        },
        locateTarget: targetWp ? { x: targetWp.x, y: targetWp.y, wpId: targetWp.id } : null,
      }
    }

    if (activeDockMode === 'patrol_loop') {
      const targetWp =
        selVertex?.kind === 'patrol_loop'
          ? route?.waypoints.find((w) => w.id === selVertex.ownerId) ?? point
          : point
      const loopPts = targetWp?.patrol_loop
      const canDelVertex =
        selVertex?.kind === 'patrol_loop' &&
        !!targetWp &&
        selVertex.ownerId === targetWp.id &&
        Array.isArray(loopPts) &&
        loopPts.length > 2 &&
        selVertex.index >= 0 &&
        selVertex.index < loopPts.length
      const hasLoop =
        !!targetWp &&
        targetWp.patrol_loop_repeats !== 0 &&
        ((targetWp.patrol_loop?.length ?? 0) >= 2 ||
          (targetWp.soft_fence?.length ?? 0) >= 3 ||
          (targetWp.farm_fence_radius_m ?? 0) > 0 ||
          (targetWp.farm_seconds ?? 0) > 0)
      return {
        hint: canDelVertex
          ? `巡逻环顶点 #${selVertex!.index + 1}`
          : hasLoop
            ? `已选巡逻环 · ${targetWp!.name || `#${selectedIndex + 1}`}`
            : '点巡逻环选中 · 拖顶点微调',
        deleteLabel: canDelVertex ? '删顶点' : '删巡逻环',
        canDelete: canDelVertex || hasLoop,
        onDelete: () => {
          if (!targetWp) return
          if (canDelVertex && loopPts) {
            const nextLoop = loopPts.filter((_, i) => i !== selVertex!.index)
            draft.setSelectedFenceVertex(null)
            draft.edit((r) => {
              const t = r.waypoints.find((w) => w.id === targetWp.id)
              if (t) t.patrol_loop = nextLoop
            })
          } else if (hasLoop) {
            draft.setSelectedFenceVertex(null)
            draft.edit((r) => {
              const t = r.waypoints.find((w) => w.id === targetWp.id)
              if (!t) return
              delete t.patrol_loop
              t.patrol_loop_repeats = 0
            })
          }
        },
        locateTarget: targetWp ? { x: targetWp.x, y: targetWp.y, wpId: targetWp.id } : null,
      }
    }

    if (activeDockMode === 'hard_fence') {
      if (draft.drawingHardFence.length > 0) {
        return {
          hint: `手绘中 ${draft.drawingHardFence.length} 点`,
          deleteLabel: '撤一点',
          canDelete: true,
          onDelete: () => draft.setDrawingHardFence(draft.drawingHardFence.slice(0, -1)),
          locateTarget: null,
        }
      }
      const targetHf =
        selVertex?.kind === 'hard_fence'
          ? hardFences.find((x) => x.id === selVertex.ownerId) ?? activeHardFence
          : activeHardFence
      const canDelVertex =
        selVertex?.kind === 'hard_fence' &&
        !!targetHf &&
        selVertex.ownerId === targetHf.id &&
        targetHf.points.length > 3 &&
        selVertex.index >= 0 &&
        selVertex.index < targetHf.points.length
      return {
        hint: canDelVertex
          ? `硬围栏顶点 #${selVertex!.index + 1}`
          : targetHf
            ? `已选 ${targetHf.name || '硬围栏'} (${targetHf.points.length}点)`
            : '点空白手绘 · 点块选中',
        deleteLabel: canDelVertex ? '删顶点' : '删围栏',
        canDelete: canDelVertex || !!targetHf,
        onDelete: () => {
          if (!targetHf) return
          if (canDelVertex) {
            draft.setSelectedFenceVertex(null)
            draft.edit((r) => {
              const item = r.farm_profile?.hard_fences?.find((x) => x.id === targetHf.id)
              if (item && item.points.length > 3) item.points.splice(selVertex!.index, 1)
            })
          } else {
            draft.setSelectedFenceVertex(null)
            draft.setActiveHardFenceId(null)
            draft.edit((r) => {
              if (!r.farm_profile) return
              r.farm_profile.hard_fences = (r.farm_profile.hard_fences ?? []).filter((x) => x.id !== targetHf.id)
            })
          }
        },
        locateTarget: targetHf?.points[0] ? { x: targetHf.points[0][0], y: targetHf.points[0][1] } : null,
      }
    }

    return {
      hint: point
        ? `已选 #${selectedIndex + 1} · ${point.name || '未命名节点'}`
        : activeDockMode === 'waypoint'
          ? '点空白加节点 · 拖点调整'
          : '点击地图或列表选节点',
      deleteLabel: '删节点',
      canDelete: !!point,
      onDelete: () => draft.removeSelected(),
      locateTarget: point ? { x: point.x, y: point.y, wpId: point.id } : null,
    }
  })()

  const reorder = (from: number, to: number) =>
    draft.edit((r) => {
      if (to < 0 || to >= r.waypoints.length || from === to) return
      const [p] = r.waypoints.splice(from, 1)
      r.waypoints.splice(to, 0, p)
    })

  return (
    <div data-shiny-workshop className="flex h-full min-w-0 flex-col overflow-hidden">
      {!embedded && (
        <>
          {/* 顶部切换栏：与线路页同款居中滑块 */}
          <div className="flex shrink-0 items-center justify-between gap-2 border-b bg-muted/20 px-4 py-2">
            <Segmented
              aria-label="刷闪工坊视图切换"
              className="w-full"
              value={shinyLabTab}
              onValueChange={(v) => setShinyLabTab(v === 'editor' ? 'editor' : 'history')}
              options={[
                { value: 'history', label: '历史记录' },
                { value: 'editor', label: '线路编辑' },
              ]}
            />
          </div>

          {/* 全局运行时条：独立模式下保留；嵌入统一线路页时已迁往刷闪任务页 */}
          <div className="flex shrink-0 items-center gap-1.5 border-b bg-muted/10 px-3 py-1.5 text-xs">
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={readonly || saveGlobalPrefsMut.isPending}
              title={`全局排轴（对所有刷闪线路生效）：${globalRotationSummary}（${globalRotationProfile.scan_switch_enabled !== false ? '1/2/3切人扫闪开' : '切人扫闪关'}）`}
              className="h-7 min-w-0 flex-1 justify-between gap-1.5 px-2 text-[11px]"
              onClick={() => setRotationModalOpen(true)}
            >
              <span className="inline-flex min-w-0 items-center gap-1 truncate">
                <SlidersHorizontal className="size-3 shrink-0 text-primary" />
                <span className="truncate font-medium">全局排轴</span>
              </span>
              <span className="max-w-[58%] truncate text-[10px] font-normal text-muted-foreground">
                {globalRotationProfile.smart_mash
                  ? `${globalSmartChars.length === 1 ? `${globalSmartChars[0]}号` : globalSmartChars.join('/')}·${globalSkillTag}`
                  : `${globalRotationProfile.actions.length}步·${globalSkillTag}`}
              </span>
            </Button>
            <label
              title="全局运行时强制所有刷闪线路的所有途经节点启用实时 A* 绕障；关闭后按各线路单节点勾选执行"
              className="flex h-7 shrink-0 cursor-pointer items-center gap-1.5 rounded-md border bg-background/70 px-2 text-[11px]"
            >
              <RouteIcon className="size-3 text-emerald-500" />
              <span className="whitespace-nowrap font-medium text-foreground">强制实时 A*</span>
              <Checkbox
                disabled={readonly || saveGlobalPrefsMut.isPending}
                checked={globalForceAstar}
                onCheckedChange={(checked) => {
                  const on = checked === true
                  saveGlobalPrefsMut.mutate({ force_realtime_astar: on })
                }}
              />
            </label>
          </div>
        </>
      )}

      {effectiveTab === 'editor' && (
        <div className="flex shrink-0 items-center gap-1.5 border-b px-3 py-1.5">
          {route && (
            <span
              className={
                draft.dirty
                  ? 'inline-flex items-center gap-1 text-[11px] font-medium text-warning'
                  : 'text-[11px] text-muted-foreground'
              }
            >
              {draft.dirty && <span className="size-1.5 rounded-full bg-warning" />}
              {draft.dirty ? '草稿 · 未保存' : '已保存'}
            </span>
          )}
          <div className="ml-auto flex items-center gap-1">
            <Button
              size="sm"
              className="h-7 gap-1 px-2.5 text-xs"
              disabled={busy || !route || route.waypoints.length < 2 || !draft.dirty}
              onClick={() => void saveRoute()}
            >
              <Save className="size-3.5" />
              保存
            </Button>
            <Popover open={newMenuOpen} onOpenChange={setNewMenuOpen}>
              <PopoverTrigger asChild>
                <Button
                  size="icon-sm"
                  variant="outline"
                  className="size-7"
                  aria-label="新建刷闪线路"
                  title="新建或复制刷闪线路"
                  disabled={busy}
                >
                  <Plus className="size-3.5" />
                </Button>
              </PopoverTrigger>
              <PopoverContent align="end" aria-label="新建刷闪线路菜单" className="w-48 space-y-1 p-1.5">
                <Button size="sm" variant="ghost" className="w-full justify-start gap-2 text-xs" onClick={() => void createBlankShiny()}>
                  <RouteIcon className="size-3.5" />新建刷闪线路
                </Button>
                <Button size="sm" variant="ghost" className="w-full justify-start gap-2 text-xs" disabled={!route} onClick={() => void duplicateCurrentShiny()}>
                  <Copy className="size-3.5" />复制当前线路
                </Button>
              </PopoverContent>
            </Popover>
            <Button
              size="icon-sm"
              variant="ghost"
              className="size-7 text-destructive hover:bg-destructive/10 hover:text-destructive"
              aria-label="删除当前刷闪线路"
              title={
                !route
                  ? '未选择刷闪线路'
                  : !shinyLibrary.some((r) => r.id === route.id)
                    ? '未保存草稿无需删除'
                    : route.is_default
                      ? '删除当前默认刷闪线路（可通过「更多 → 恢复全部出厂线路」找回）'
                      : '删除当前刷闪线路'
              }
              disabled={busy || readonly || !route || !shinyLibrary.some((r) => r.id === route.id)}
              onClick={() => void deleteRoute()}
            >
              <Trash2 className="size-3.5" />
            </Button>
            <Popover open={moreOpen} onOpenChange={setMoreOpen}>
              <PopoverTrigger asChild>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  className="size-7"
                  aria-label="刷闪线路更多操作"
                  title="线路管理、导入导出与分享"
                  disabled={busy}
                >
                  <Ellipsis className="size-3.5" />
                </Button>
              </PopoverTrigger>
              <PopoverContent align="end" aria-label="刷闪线路管理" className="w-64 space-y-2 p-2">
                <div className="px-2 pt-1 pb-0.5 text-[11px] font-medium text-muted-foreground">分享到社区</div>
                <Button
                  size="sm"
                  className="h-8 w-full justify-start gap-2 text-xs"
                  disabled={busy || !route || route.waypoints.length < 2}
                  onClick={() => void uploadToRouteHub()}
                >
                  <CloudUpload className="size-3.5" />
                  上传到线路库
                </Button>
                <p className="px-2 text-[11px] leading-snug text-muted-foreground">
                  免导出文件，直接将当前刷闪线路带入线路库发布。
                </p>

                <div className="border-t pt-2">
                  <div className="mb-1.5 px-2 text-[11px] font-medium text-muted-foreground">本地文件</div>
                  <div className="grid grid-cols-2 gap-1.5 px-1">
                    <Button size="sm" variant="outline" className="h-8 gap-1.5 text-xs" onClick={() => importInputRef.current?.click()}>
                      <Upload className="size-3.5" />
                      导入
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-8 gap-1.5 text-xs"
                      disabled={busy || !route || route.waypoints.length < 2}
                      onClick={() => void exportShinyFile()}
                    >
                      <Download className="size-3.5" />
                      导出
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      className="col-span-2 h-8 gap-1.5 text-xs"
                      disabled={busy || readonly}
                      onClick={() => folderInputRef.current?.click()}
                    >
                      <FolderUp className="size-3.5" />
                      导入路线文件夹（自动新建文件夹）
                    </Button>
                    <input
                      ref={importInputRef}
                      type="file"
                      accept=".json,application/json"
                      aria-label="导入刷闪线路 JSON"
                      className="hidden"
                      onChange={(e) => void importShinyFile(e.target.files?.[0])}
                    />
                    <input
                      ref={folderInputRef}
                      type="file"
                      multiple
                      // @ts-expect-error webkitdirectory is a non-standard directory picker supported by Chromium/WebView2
                      webkitdirectory=""
                      aria-label="导入刷闪路线文件夹"
                      className="hidden"
                      onChange={(e) => void importShinyFolderFiles(e.target.files)}
                    />
                  </div>
                </div>

                <div className="border-t pt-2">
                  <div className="mb-1 px-2 text-[11px] font-medium text-muted-foreground">维护与重置</div>
                  <div className="flex flex-col gap-0.5">
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-8 w-full justify-start gap-2 px-2 text-xs"
                      disabled={busy || !route?.waypoints.length}
                      onClick={async () => {
                        if (await confirmAction('清空当前草稿航点？可撤销，保存前不影响线路库。')) {
                          draft.clearPoints()
                          setMoreOpen(false)
                        }
                      }}
                    >
                      <Eraser className="size-3.5 text-muted-foreground" />
                      清空当前航点
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-8 w-full justify-start gap-2 px-2 text-xs"
                      disabled={busy || readonly || !route?.is_default}
                      onClick={() => route && void resetShinyRoute(route.id)}
                    >
                      <RotateCcw className="size-3.5 text-muted-foreground" />
                      重置本条为默认
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-8 w-full justify-start gap-2 px-2 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
                      disabled={busy || readonly}
                      onClick={() => void resetShinyRoute(null)}
                    >
                      <RotateCcw className="size-3.5" />
                      恢复全部出厂线路
                    </Button>
                  </div>
                </div>
              </PopoverContent>
            </Popover>
          </div>
        </div>
      )}

      {effectiveTab === 'history' ? (
        <ShinyHistoryPanel />
      ) : (
        <>

      {/* 状态与提示 */}
      {(message || taskLocked) && (
        <div className="shrink-0 space-y-1 px-3 pt-1.5 text-xs">
          {taskLocked && (
            <p className="rounded-lg border border-warning/30 bg-warning/10 px-2.5 py-1 text-warning">
              任务运行中，编辑已锁定；停止当前任务后可继续编辑。
            </p>
          )}
          {message && (
            <p
              className={
                messageTone === 'error'
                  ? 'rounded-lg border border-destructive/30 bg-destructive/10 px-2.5 py-1 text-destructive'
                  : 'rounded-lg border border-primary/20 bg-primary/5 px-2.5 py-1 text-primary'
              }
            >
              {message}
            </p>
          )}
        </div>
      )}

      {/* 主编辑区（复用线路编辑面板结构，仅含刷闪线路） */}
      <fieldset disabled={busy} className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <div className="shrink-0 space-y-1.5 px-3 py-1.5">
          <div className="flex items-center gap-1.5">
            <Popover open={newFolderOpen} onOpenChange={setNewFolderOpen}>
              <PopoverTrigger asChild>
                <span className="inline-flex shrink-0">
                  <Select
                    aria-label="刷闪线路文件夹筛选"
                    className="h-8 w-[112px] shrink-0 text-xs"
                    value={effectiveFolderFilter}
                    onValueChange={(val) => {
                      if (val === '__new__') {
                        if (!readonly) setNewFolderOpen(true)
                        return
                      }
                      setFolderFilter(val)
                      const nextList =
                        val === '__all__'
                          ? shinyLibrary
                          : val === '__default__'
                            ? shinyLibrary.filter((r) => !(r.folder || '').trim())
                            : shinyLibrary.filter((r) => (r.folder || '').trim() === val)
                      if (nextList.length > 0 && (!route || !nextList.some((r) => r.id === route.id)) && !draft.dirty) {
                        void choose(nextList[0].id)
                      }
                    }}
                    options={[
                      { value: '__all__', label: '全部' },
                      { value: '__default__', label: '默认' },
                      ...folders.map((f) => ({ value: f, label: f })),
                      ...(!readonly ? [{ value: '__new__', label: '+ 新建文件夹' }] : []),
                    ]}
                  />
                </span>
              </PopoverTrigger>
              <PopoverContent align="start" className="w-56 space-y-2 p-2.5">
                <div className="text-xs font-medium">新建线路文件夹</div>
                <Input
                  value={newFolderInput}
                  onChange={(e) => setNewFolderInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && newFolderInput.trim()) {
                      const name = newFolderInput.trim()
                      void folderManage
                        .mutateAsync({ action: 'create', name })
                        .then(() => {
                          setFolderFilter(name)
                          setNewFolderInput('')
                          setNewFolderOpen(false)
                        })
                        .catch((err) => {
                          setMessageTone('error')
                          setMessage(err instanceof Error ? err.message : '新建文件夹失败')
                        })
                    }
                  }}
                  maxLength={60}
                  placeholder="输入文件夹名"
                  className="h-7 text-xs"
                />
                <div className="flex justify-end gap-1">
                  <Button size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => setNewFolderOpen(false)}>
                    取消
                  </Button>
                  <Button
                    size="sm"
                    className="h-6 px-2 text-[11px]"
                    disabled={!newFolderInput.trim() || folderManage.isPending}
                    onClick={() => {
                      const name = newFolderInput.trim()
                      if (!name) return
                      void folderManage
                        .mutateAsync({ action: 'create', name })
                        .then(() => {
                          setFolderFilter(name)
                          setNewFolderInput('')
                          setNewFolderOpen(false)
                        })
                        .catch((err) => {
                          setMessageTone('error')
                          setMessage(err instanceof Error ? err.message : '新建文件夹失败')
                        })
                    }}
                  >
                    确定
                  </Button>
                </div>
              </PopoverContent>
            </Popover>
            <Select
              aria-label="选择刷闪线路"
              className="h-8 min-w-0 flex-1 text-xs"
              value={
                route &&
                (filteredShinyLibrary.some((r) => r.id === route.id) ||
                  effectiveFolderFilter === '__all__' ||
                  (effectiveFolderFilter === '__default__'
                    ? !(route.folder || '').trim()
                    : (route.folder || '').trim() === effectiveFolderFilter))
                  ? route.id
                  : ''
              }
              onValueChange={(id) => void choose(id)}
              options={[
                ...filteredShinyLibrary.map((r) => ({ value: r.id, label: `${r.name} (${r.waypoints.length}点)` })),
                ...(route &&
                !filteredShinyLibrary.some((r) => r.id === route.id) &&
                (effectiveFolderFilter === '__all__' ||
                  (effectiveFolderFilter === '__default__'
                    ? !(route.folder || '').trim()
                    : (route.folder || '').trim() === effectiveFolderFilter))
                  ? [{ value: route.id, label: `${route.name} · 草稿 (${route.waypoints.length}点)` }]
                  : []),
              ]}
              placeholder={
                filteredShinyLibrary.length === 0
                  ? shinyLibrary.length === 0
                    ? '暂无刷闪线路，可搜索奇波自动生线或点 + 新建'
                    : '该文件夹暂无刷闪线路'
                  : '选择刷闪线路'
              }
            />
          </div>
          {route && (
            <div className="flex items-center gap-1.5">
              <Popover open={folderMenuOpen} onOpenChange={setFolderMenuOpen}>
                <PopoverTrigger asChild>
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="outline"
                    className="size-8 shrink-0"
                    aria-label="调整所属文件夹"
                    title={`所属文件夹：${(route.folder || '').trim() || '默认'}（点击修改）`}
                    disabled={readonly}
                  >
                    <Folder className="size-3.5 text-muted-foreground" />
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="start" className="w-48 space-y-1 p-1.5">
                  <div className="px-2 py-1 text-[11px] font-medium text-muted-foreground">归入文件夹</div>
                  <button
                    type="button"
                    className="flex w-full items-center justify-between rounded px-2 py-1 text-left text-xs hover:bg-muted"
                    onClick={() => {
                      draft.edit((r) => {
                        r.folder = ''
                      })
                      setFolderMenuOpen(false)
                    }}
                  >
                    <span>默认</span>
                    {!(route.folder || '').trim() && <Check className="size-3.5 text-primary" />}
                  </button>
                  {folders.map((f) => (
                    <button
                      key={f}
                      type="button"
                      className="flex w-full items-center justify-between rounded px-2 py-1 text-left text-xs hover:bg-muted"
                      onClick={() => {
                        draft.edit((r) => {
                          r.folder = f
                        })
                        setFolderMenuOpen(false)
                      }}
                    >
                      <span className="truncate">{f}</span>
                      {(route.folder || '').trim() === f && <Check className="size-3.5 shrink-0 text-primary" />}
                    </button>
                  ))}
                </PopoverContent>
              </Popover>
              <span
                className="shrink-0 rounded-md border bg-muted/60 px-2 py-1 font-mono text-[11px] text-muted-foreground"
                title={`编号：${route.id}`}
              >
                {shortRouteId(route.id)}
              </span>
              <Input
                aria-label="刷闪线路名称"
                className="h-8 min-w-0 flex-1 text-xs"
                maxLength={160}
                placeholder="输入刷闪线路名称"
                value={route.name}
                onFocus={() => draft.beginEdit('route:name')}
                onBlur={() => draft.endEdit('route:name')}
                onChange={(e) => draft.edit((r) => { r.name = e.target.value }, 'route:name')}
              />
            </div>
          )}

          {/* 奇波自动生线区：置于编辑线路名行底部，地图选点紧跟在「自动生线 >」右侧 */}
          <div className="space-y-1.5 border-t pt-1.5">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                className="inline-flex shrink-0 items-center gap-1 text-left text-xs font-medium text-foreground"
                onClick={() => setPlannerOpen((v) => !v)}
              >
                <Wand2 className="size-3.5 shrink-0 text-amber-500" />
                <span>自动生线</span>
                {plannerOpen ? (
                  <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
                ) : (
                  <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />
                )}
                {selectedSpecies.length > 0 && (
                  <span className="rounded-full bg-amber-500/15 px-1.5 py-px text-[10px] font-medium text-amber-700 dark:text-amber-300">
                    已选 {selectedSpecies.length}
                  </span>
                )}
              </button>
              <Button
                size="sm"
                variant={draft.spawnPickMode ? 'default' : 'outline'}
                className={`h-6 shrink-0 gap-1 px-2 text-[11px] ${
                  draft.spawnPickMode ? 'bg-amber-500 text-white hover:bg-amber-600' : ''
                }`}
                disabled={busy || planBusy}
                title={
                  draft.spawnPickMode
                    ? '点击确认按当前选中的奇波刷新点自动生成刷闪线路'
                    : '在地图上直接点选若干奇波刷新点，再点此按钮确认生线'
                }
                onClick={() => void handleSpawnPickButton()}
              >
                <MapPin className="size-3" />
                {draft.spawnPickMode
                  ? planBusy
                    ? '生成中…'
                    : draft.pickedSpawns.length > 0
                      ? `确认生成 (${draft.pickedSpawns.length})`
                      : '退出选点'
                  : '地图选点'}
              </Button>
              {draft.spawnPickMode && (
                <Button
                  size="icon-sm"
                  variant="ghost"
                  className="size-6 shrink-0"
                  title="取消地图选点"
                  disabled={planBusy}
                  onClick={() => {
                    draft.setSpawnPickMode(false)
                    setMessage('')
                  }}
                >
                  <X className="size-3.5" />
                </Button>
              )}
              <span className="ml-auto shrink-0 truncate text-[10px] text-muted-foreground">
                {nav2dAvailable
                  ? meshAvailable
                    ? '2D 导航图 · Mesh 增强'
                    : '2D 导航图'
                  : meshAvailable
                    ? '3D Mesh'
                    : '2D 路网'}
              </span>
            </div>

            {draft.spawnPickMode && (
              <div className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-800 dark:text-amber-200">
                <span className="min-w-0 truncate">
                  {draft.pickedSpawns.length > 0
                    ? `已点选 ${draft.pickedSpawns.length} 个刷新点，继续点选或点「确认生成」`
                    : '请点击地图上的奇波刷新点进行多选'}
                </span>
                {draft.pickedSpawns.length > 0 && (
                  <button
                    type="button"
                    className="shrink-0 text-[10px] underline hover:opacity-80"
                    onClick={() => draft.clearPickedSpawns()}
                  >
                    清空
                  </button>
                )}
              </div>
            )}

            {plannerOpen && (
              <div className="mt-1 space-y-2 rounded-lg border bg-muted/20 p-2">
                <div className="relative">
                  <Search className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    className="h-7 pl-7 text-xs"
                    placeholder="搜索要刷的奇波名称…"
                    value={speciesSearch}
                    onChange={(e) => setSpeciesSearch(e.target.value)}
                  />
                </div>

                {selectedSpecies.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {selectedSpecies.map((name) => (
                      <span
                        key={name}
                        className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-700 dark:text-amber-300"
                      >
                        {name}
                        <button
                          type="button"
                          onClick={() => setSelectedSpecies((prev) => prev.filter((x) => x !== name))}
                        >
                          <X className="size-2.5" />
                        </button>
                      </span>
                    ))}
                  </div>
                )}

                <div className="max-h-32 space-y-0.5 overflow-y-auto rounded border bg-background p-1">
                  {catalogQ.isLoading ? (
                    <div className="py-3 text-center text-[11px] text-muted-foreground">加载地图奇波目录…</div>
                  ) : speciesList.length === 0 ? (
                    <div className="py-3 text-center text-[11px] text-muted-foreground">未找到匹配的奇波</div>
                  ) : (
                    speciesList.slice(0, 60).map((sp) => {
                      const checked = selectedSpecies.includes(sp.name)
                      return (
                        <button
                          key={sp.species_id}
                          type="button"
                          className="flex w-full items-center justify-between rounded px-2 py-1 text-left text-xs hover:bg-muted"
                          onClick={() =>
                            setSelectedSpecies((prev) =>
                              prev.includes(sp.name) ? prev.filter((x) => x !== sp.name) : [...prev, sp.name],
                            )
                          }
                        >
                          <span className="inline-flex items-center gap-1.5 truncate">
                            <span
                              className={`grid size-3.5 place-items-center rounded border ${
                                checked ? 'border-amber-500 bg-amber-500 text-white' : 'border-muted-foreground/40'
                              }`}
                            >
                              {checked && <Check className="size-2.5" />}
                            </span>
                            <span className="truncate">{sp.name}</span>
                          </span>
                          <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{sp.count}点</span>
                        </button>
                      )
                    })
                  )}
                </div>

                <div className="flex items-center justify-between gap-2 pt-0.5">
                  <label className="inline-flex items-center gap-1 text-[11px] text-muted-foreground">
                    巡逻圈数
                    <Input
                      type="number"
                      min={0}
                      max={10}
                      className="h-6 w-12 px-1 text-center font-mono text-xs"
                      value={planRepeats}
                      onChange={(e) => setPlanRepeats(Math.max(0, Math.min(10, Math.round(Number(e.target.value) || 0))))}
                    />
                  </label>
                  <Button
                    size="sm"
                    className="h-7 gap-1 px-2.5 text-xs"
                    disabled={busy || planBusy || selectedSpecies.length === 0}
                    onClick={() => void runAutoPlan()}
                  >
                    <Wand2 className="size-3" />
                    {planBusy ? '生成中…' : 'A* 自动生线'}
                  </Button>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* 节点工具栏 + 3 种智能补点（无 Mesh 可用） */}
        <div className="flex shrink-0 items-center justify-between gap-1 border-y bg-muted/20 px-3 py-1">
          <div className="flex min-w-0 items-center gap-1.5">
            <h2 className="shrink-0 text-xs font-medium text-foreground">
              节点{' '}
              <span className="rounded bg-muted px-1 py-px font-mono text-[10px] text-muted-foreground">
                {route?.waypoints.length ?? 0}
              </span>
            </h2>
            {route && <WaypointTools key={`${mid}/${route.id}`} geometry={geometry.data} disabled={busy} />}
          </div>
          <div className="flex shrink-0 items-center gap-0.5">
            {route && (
              <Popover open={smartFillOpen} onOpenChange={setSmartFillOpen}>
                <PopoverTrigger asChild>
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-6 gap-1 px-1.5 text-[11px]"
                    title="按 2D 5状态导航图与硬围栏（可选 3D Mesh 增强）自动在相邻节点间 A* 补点"
                    disabled={busy || smartFillBusy || route.waypoints.length < 2}
                  >
                    <Sparkles className="size-3 text-primary" />
                    {smartFillBusy ? '补点中…' : '智能补点'}
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="end" className="w-60 space-y-1 p-1.5">
                  <div className="px-2 py-1 text-[11px] font-medium text-muted-foreground">
                    选择 A* 补点方式（基于 2D 5状态导航图）
                  </div>
                  {(
                    [
                      { mode: 'ground', label: '地面避障补点', desc: '沿 2D 导航图绕开障碍与硬围栏', Icon: Footprints },
                      { mode: 'flight', label: '飞行防撞补点', desc: '高空直飞与净空过渡', Icon: Plane },
                      { mode: 'hybrid', label: '地空混合补点', desc: '近距走地面避障，长距飞行', Icon: Sparkles },
                    ] as const
                  ).map(({ mode, label, desc, Icon }) => (
                    <button
                      key={mode}
                      type="button"
                      disabled={smartFillBusy}
                      className="flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left hover:bg-muted disabled:opacity-50"
                      onClick={async () => {
                        if (!route || route.waypoints.length < 2 || smartFillBusy) return
                        setSmartFillOpen(false)
                        setSmartFillBusy(true)
                        setMessageTone('info')
                        setMessage(`正在执行${label}…`)
                        try {
                          const res = await api.shinyLabOptimizeNoMeshPath({
                            map_id: mid,
                            waypoints: route.waypoints,
                            mode,
                            hard_fences: hardFences,
                          })
                          if (!res.ok || !res.waypoints) {
                            setMessageTone('error')
                            setMessage(res.error || `${label}失败`)
                          } else {
                            draft.edit((r) => {
                              r.waypoints = res.waypoints!
                            })
                            setMessageTone('info')
                            setMessage(
                              `${label}完成：新增 ${res.added_count ?? 0} 点（${res.navmesh_used ? '3D Mesh 增强' : '2D 5状态导航图 + 硬围栏 A*'}，可撤销）`,
                            )
                          }
                        } catch (err) {
                          setMessageTone('error')
                          setMessage(err instanceof Error ? err.message : `${label}失败`)
                        } finally {
                          setSmartFillBusy(false)
                        }
                      }}
                    >
                      <Icon className="mt-0.5 size-3.5 shrink-0 text-primary" />
                      <span className="min-w-0 flex-1">
                        <span className="block text-xs font-medium text-foreground">{label}</span>
                        <span className="block text-[10px] text-muted-foreground">{desc}</span>
                      </span>
                    </button>
                  ))}
                </PopoverContent>
              </Popover>
            )}
            <Button
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[11px]"
              disabled={!draft.history.length}
              onClick={draft.undo}
            >
              撤销
            </Button>
            <Button
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[11px]"
              disabled={!draft.future.length}
              onClick={draft.redo}
            >
              重做
            </Button>
          </div>
        </div>

        {/* 软围栏、硬围栏、排轴与实时 A* */}
        {route?.farm_profile && (
          <FarmProfileEditor
            route={route}
            disabled={busy}
            onToggleSoftFenceEdit={() => setDockMode(draft.fenceEditMode === 'soft_fence' ? 'browse' : 'soft_fence')}
            onSelectSoftZone={(wpId, x, y) => {
              draft.select(wpId)
              setDockMode('soft_fence')
              mapController.flyTo(x, y)
            }}
            hardFenceHeader={
              <div className="flex min-w-0 items-center justify-between gap-1 rounded-md border border-rose-500/25 bg-rose-500/5 px-1.5 py-0.5">
                <button
                  type="button"
                  className="inline-flex min-w-0 items-center gap-1 text-xs font-medium text-foreground"
                  title="展开或收起硬围栏详情"
                  onClick={() => setHardFencePanelOpen((v) => !v)}
                >
                  <ShieldAlert className="size-3.5 shrink-0 text-rose-500" />
                  <span className="whitespace-nowrap">硬围栏</span>
                  <span className="shrink-0 rounded bg-rose-500/15 px-1 py-px font-mono text-[10px] text-rose-600 dark:text-rose-400">
                    {hardFences.length}
                  </span>
                  {hardFencePanelOpen ? (
                    <ChevronDown className="size-3 shrink-0 text-muted-foreground" />
                  ) : (
                    <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
                  )}
                </button>
                <div className="flex shrink-0 items-center gap-0.5">
                  <Button
                    size="sm"
                    variant={draft.fenceEditMode === 'hard_fence' ? 'default' : 'outline'}
                    className="h-5 px-1.5 text-[10px]"
                    title="在地图上手绘障碍硬围栏多边形"
                    onClick={() => setDockMode(draft.fenceEditMode === 'hard_fence' ? 'browse' : 'hard_fence')}
                  >
                    {draft.fenceEditMode === 'hard_fence' ? '手绘中' : '手绘'}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-5 gap-0.5 px-1.5 text-[10px]"
                    disabled={!canAutoGenerateHardFences || hardFenceBusy || route.waypoints.length === 0}
                    title={
                      canAutoGenerateHardFences
                        ? '按 2D 5状态导航图（或可选 3D Mesh）一键提取线路周边障碍生成可编辑硬围栏'
                        : '当前地图暂无 2D 导航图或 Mesh，请使用手绘'
                    }
                    onClick={() => void generateHardFencesAuto()}
                  >
                    <RefreshCw className={`size-2.5 ${hardFenceBusy ? 'animate-spin' : ''}`} />
                    生成
                  </Button>
                </div>
              </div>
            }
            hardFenceDrawer={
              (hardFencePanelOpen || (draft.fenceEditMode === 'hard_fence' && draft.drawingHardFence.length > 0)) ? (
                <div className="space-y-1.5 rounded-lg border border-rose-500/25 bg-rose-500/5 px-2.5 py-1.5">
                  {draft.fenceEditMode === 'hard_fence' && draft.drawingHardFence.length > 0 && (
                    <div className="flex items-center justify-between rounded border border-rose-500/40 bg-background px-2 py-1 text-[11px]">
                      <span className="text-rose-600 dark:text-rose-400">
                        正在手绘：已点 {draft.drawingHardFence.length} 顶点
                      </span>
                      <div className="flex items-center gap-1">
                        <Button size="sm" className="h-5 px-2 text-[10px]" disabled={draft.drawingHardFence.length < 3} onClick={finishDrawingHardFence}>
                          闭合完成
                        </Button>
                        <Button size="sm" variant="ghost" className="h-5 px-1.5 text-[10px]" onClick={() => draft.setDrawingHardFence([])}>
                          取消
                        </Button>
                      </div>
                    </div>
                  )}

                  {hardFencePanelOpen && (
                    <div className="space-y-1">
                      {hardFences.length === 0 ? (
                        <p className="text-[11px] text-muted-foreground">
                          暂无硬围栏。点击「手绘」点选障碍区域，或点击「生成」自动提取障碍多边形。
                        </p>
                      ) : (
                        <>
                          <p className="text-[11px] text-muted-foreground">
                            硬围栏用于标定不可通行障碍，A* 避障与巡逻会自动绕行；点击下方围栏可定位并编辑。
                          </p>
                          <div className="flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                            {hardFences.map((hf, idx) => {
                              const active = draft.activeHardFenceId === hf.id
                              return (
                                <span
                                  key={hf.id}
                                  className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] ${
                                    active
                                      ? 'border-rose-500 bg-rose-500/15 text-rose-700 dark:text-rose-300'
                                      : 'border-border bg-background text-foreground'
                                  }`}
                                >
                                  <button
                                    type="button"
                                    onClick={() => {
                                      draft.setActiveHardFenceId(hf.id)
                                      setDockMode('hard_fence')
                                      if (hf.points[0]) mapController.flyTo(hf.points[0][0], hf.points[0][1])
                                    }}
                                  >
                                    {hf.name || `硬围栏 ${idx + 1}`} ({hf.points.length}点)
                                  </button>
                                  <button
                                    type="button"
                                    className="text-muted-foreground hover:text-destructive"
                                    onClick={() =>
                                      draft.edit((r) => {
                                        if (!r.farm_profile) return
                                        r.farm_profile.hard_fences = (r.farm_profile.hard_fences ?? []).filter((x) => x.id !== hf.id)
                                      })
                                    }
                                  >
                                    <X className="size-2.5" />
                                  </button>
                                </span>
                              )
                            })}
                          </div>
                          <div className="flex justify-end">
                            <button
                              type="button"
                              className="text-[10px] text-destructive hover:underline"
                              onClick={() =>
                                draft.edit((r) => {
                                  if (r.farm_profile) r.farm_profile.hard_fences = []
                                })
                              }
                            >
                              清空全部硬围栏
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  )}
                </div>
              ) : null
            }
          />
        )}

        {/* 航点列表与属性 */}
        {route ? (
          <WaypointTimeline
            route={route}
            selected={draft.selected}
            selectionRevision={draft.selectionRevision}
            select={(sel) => {
              draft.select(sel.id)
              mapController.flyTo(sel.x, sel.y)
            }}
            reorder={reorder}
            insert={(before) => draft.insertBetween(before)}
            mode={draft.setLegMode}
            properties={(sel, idx) => (
              <WaypointProperties
                route={route}
                point={sel}
                index={idx}
                geometry={geometry.data}
                change={(patch, groupKey) =>
                  draft.edit((current) => {
                    const target = current.waypoints.find((p) => p.id === sel.id)
                    if (target) Object.assign(target, patch)
                  }, groupKey)
                }
              />
            )}
          />
        ) : (
          <p className="px-4 py-8 text-center text-sm text-muted-foreground">
            点击上方「搜索自选奇波 · A* 自动生线」或右上角 ＋ 创建你的第一条刷闪线路。
          </p>
        )}
      </fieldset>

      {/* 底部地图交互模式切换栏：左侧 浏览/节点/软围栏/巡逻环/硬围栏，右侧 飞行/陆行 */}
      <fieldset disabled={busy} className="min-w-0 w-full shrink-0 space-y-1.5 overflow-hidden border-t bg-muted/15 px-3 py-2">
        <div className="flex items-center gap-1.5">
          <Segmented
            aria-label="刷闪地图编辑工具"
            className="w-fit shrink-0 [&_button]:h-6 [&_button]:min-w-0 [&_button]:px-1.5 [&_button]:text-[11px]"
            value={activeDockMode}
            onValueChange={setDockMode}
            options={[
              { value: 'browse', label: '浏览', disabled: !route },
              { value: 'waypoint', label: '节点', disabled: !route },
              { value: 'soft_fence', label: '软围栏', disabled: !route },
              { value: 'patrol_loop', label: '巡逻环', disabled: !route },
              { value: 'hard_fence', label: '硬围栏', disabled: !route },
            ]}
          />
          <Segmented
            aria-label="新绘制默认移动方式"
            className="ml-auto w-fit shrink-0 rounded-full p-0.5 [&_button]:h-6 [&_button]:rounded-full [&_button]:px-1.5 [&_button]:text-[11px]"
            value={draft.newLegGround ? 'ground' : 'flight'}
            options={[
              {
                value: 'flight',
                label: (
                  <span aria-label="飞机航线" className="inline-flex items-center gap-0.5">
                    <Plane className="size-3 text-primary" />
                    <span>飞行</span>
                  </span>
                ),
              },
              {
                value: 'ground',
                label: (
                  <span aria-label="脚印路线" className="inline-flex items-center gap-0.5">
                    <Footprints className="size-3 text-warning" />
                    <span>陆行</span>
                  </span>
                ),
              },
            ]}
            onValueChange={(value) => draft.setNewLegMode(value === 'ground')}
          />
        </div>
        {(() => {
          const oob = (route?.waypoints ?? [])
            .map((w, idx) => ({
              w,
              idx,
              out: countLoopVerticesOutsideSoftFence(w.patrol_loop, w.soft_fence, w.patrol_loop_repeats),
            }))
            .filter((x) => x.out > 0)
          if (oob.length === 0) return null
          const first = oob[0]
          return (
            <button
              type="button"
              className="flex w-full items-center gap-1.5 rounded-lg border border-amber-500/45 bg-amber-500/12 px-2 py-1 text-left text-[11px] text-amber-700 hover:bg-amber-500/20 dark:text-amber-300"
              onClick={() => {
                draft.select(first.w.id)
                mapController.flyTo(first.w.x, first.w.y)
              }}
              title="点击定位到超出软围栏的巡逻环节点"
            >
              <ShieldAlert className="size-3.5 shrink-0" />
              <span className="min-w-0 flex-1 truncate">
                巡逻环超出软围栏：{oob.map((x) => `#${x.idx + 1}(${x.out}点)`).join('、')}
              </span>
            </button>
          )
        })()}
        <div className="flex min-w-0 w-full items-center gap-1 overflow-hidden rounded-lg bg-muted/50 px-2 py-1">
          <span className="min-w-0 flex-1 truncate text-[11px] text-muted-foreground" title={dockInfo.hint}>
            {dockInfo.hint}
          </span>
          <Button
            size="icon-sm"
            variant="ghost"
            className="size-6 shrink-0"
            title="定位到当前选中项"
            disabled={!dockInfo.locateTarget}
            onClick={() => {
              const t = dockInfo.locateTarget
              if (!t) return
              if (t.wpId) draft.select(t.wpId)
              mapController.flyTo(t.x, t.y)
            }}
          >
            <LocateFixed className="size-3.5" />
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-6 shrink-0 px-1.5 text-xs text-destructive"
            disabled={!dockInfo.canDelete}
            onClick={dockInfo.onDelete}
          >
            <Trash2 className="size-3.5" />
            {dockInfo.deleteLabel}
          </Button>
        </div>
      </fieldset>
        </>
      )}

      {rotationModalOpen && (
        <RotationEditorModal
          open={rotationModalOpen}
          profile={globalRotationProfile}
          onClose={() => setRotationModalOpen(false)}
          onApply={(next) => {
            saveRotationPrefs(next)
            saveGlobalPrefsMut.mutate({ rotation: next })
          }}
        />
      )}
    </div>
  )
}
