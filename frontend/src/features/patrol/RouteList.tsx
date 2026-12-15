import { type ReactNode, useMemo, useState } from 'react'
import {
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronRight,
  Ellipsis,
  Eye,
  EyeOff,
  FolderInput,
  FolderOpen,
  Pencil,
  Plus,
  Trash2,
} from 'lucide-react'
import { Checkbox } from '@/components/ui/checkbox'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { isFarmRoute, isGatherRoute, RecordedRouteBadge, RoutePurposeBadge, shortRouteId } from '@/features/routes/RecordedRouteBadge'
import { confirmAction } from '@/lib/dialogs'
import {
  useConfigItem,
  useConfigSchema,
  useConfigSet,
  useRouteFolderManage,
  useRoutes,
  useRoutesFolderAssign,
} from '@/lib/queries'
import { cn } from '@/lib/utils'
import { useUi } from '@/stores/ui'

export const ROUTE_KEY = '巡航航线'
const PREFS_STORAGE_KEY = 'apap_route_prefs_v1'
const DEFAULT_FOLDER_KEY = '__default__'

interface MapRoutePrefs {
  order: string[]
  hidden: string[]
}

type AllRoutePrefs = Record<string, MapRoutePrefs>

function loadRoutePrefs(): AllRoutePrefs {
  try {
    const raw = window.localStorage.getItem(PREFS_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as AllRoutePrefs) : {}
  } catch {
    return {}
  }
}

function saveRoutePrefs(prefs: AllRoutePrefs) {
  try {
    window.localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(prefs))
  } catch {
    // ignore quota / private mode errors
  }
}

const isQuickScanId = (id: string) => id.startsWith('qs-')
const isClassicStandardId = (id: string) => /^\d+$/.test(id)

/** 航线勾选：快扫78m / 标准45m 自动分流，支持全选/全不选、已勾选计数、排序与隐藏。 */
export function RouteList({ locked, following = false, purpose = 'patrol', topSlot, todayStatus }: {
  locked: boolean
  following?: boolean
  purpose?: 'patrol' | 'farm'
  topSlot?: ReactNode
  todayStatus?: Record<string, 'complete' | 'failed'>
}) {
  const item = useConfigItem(ROUTE_KEY)
  const quickScanItem = useConfigItem('快速扫描刷新')
  const quickScanOn = quickScanItem?.value === true
  const schema = useConfigSchema()
  const set = useConfigSet()
  const { mapId, setHoverRoute } = useUi()
  const activeMapId = schema.data?.map_id ?? mapId
  const library = useRoutes(activeMapId)
  const folderManage = useRouteFolderManage(activeMapId)
  const folderAssign = useRoutesFolderAssign(activeMapId)
  const activeFolder = useUi((s) => s.patrolFolderFilter)
  const setActiveFolder = useUi((s) => s.setPatrolFolderFilter)
  const [newFolderOpen, setNewFolderOpen] = useState(false)
  const [newFolderName, setNewFolderName] = useState('')
  const [renamingFolder, setRenamingFolder] = useState<string | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [moveRouteId, setMoveRouteId] = useState<string | null>(null)
  const [moveNewFolder, setMoveNewFolder] = useState('')
  const [folderError, setFolderError] = useState('')
  const [showHidden, setShowHidden] = useState(false)
  const [collapsedFolders, setCollapsedFolders] = useState<Record<string, boolean>>({})
  const [allPrefs, setAllPrefs] = useState<AllRoutePrefs>(() => loadRoutePrefs())

  const mapPrefs: MapRoutePrefs = allPrefs[activeMapId] ?? { order: [], hidden: [] }
  const hiddenSet = useMemo(() => new Set(mapPrefs.hidden), [mapPrefs.hidden])

  const updateMapPrefs = (updater: (prev: MapRoutePrefs) => MapRoutePrefs) => {
    setAllPrefs((prev) => {
      const cur = prev[activeMapId] ?? { order: [], hidden: [] }
      const next = { ...prev, [activeMapId]: updater(cur) }
      saveRoutePrefs(next)
      return next
    })
  }

  const readonlyRoutes = library.data?.readonly !== false
  const folderBusy = locked || readonlyRoutes || folderManage.isPending || folderAssign.isPending

  const folders = useMemo(() => {
    const out: string[] = []
    const seen = new Set<string>()
    for (const f of library.data?.route_store?.folders ?? []) {
      const c = f.trim()
      if (c && !seen.has(c)) {
        seen.add(c)
        out.push(c)
      }
    }
    for (const r of library.data?.route_store?.routes ?? []) {
      const c = (r.folder || '').trim()
      if (c && !seen.has(c)) {
        seen.add(c)
        out.push(c)
      }
    }
    return out
  }, [library.data])

  if (!item) return topSlot ? <section className="mt-5 first:mt-0">{topSlot}</section> : null

  const byId = new Map((library.data?.route_store?.routes ?? []).map((r) => [r.id, r]))
  const folderOf = (id: string) => (byId.get(id)?.folder || '').trim()
  const selectedList = Array.isArray(item.value) ? (item.value as string[]) : []
  const selected = new Set(selectedList)

  // Apply user custom ordering to options; fallback to folder-grouped natural name sort (001 → 002 → 003…)
  const orderIndex = new Map(mapPrefs.order.map((id, idx) => [id, idx]))
  const folderOrderIndex = new Map(folders.map((f, idx) => [f, idx + 1]))
  const displayNameOf = (id: string) => (byId.get(id)?.name || id).trim()
  const orderedOptions = [...item.options].sort((a, b) => {
    const ia = orderIndex.get(a)
    const ib = orderIndex.get(b)
    if (ia !== undefined && ib !== undefined) return ia - ib
    if (ia !== undefined) return -1
    if (ib !== undefined) return 1
    const fa = folderOf(a)
    const fb = folderOf(b)
    if (fa !== fb) {
      const fia = fa ? (folderOrderIndex.get(fa) ?? 9999) : 0
      const fib = fb ? (folderOrderIndex.get(fb) ?? 9999) : 0
      if (fia !== fib) return fia - fib
      return fa.localeCompare(fb, 'zh-CN', { numeric: true, sensitivity: 'base' })
    }
    const cmp = displayNameOf(a).localeCompare(displayNameOf(b), 'zh-CN', { numeric: true, sensitivity: 'base' })
    if (cmp !== 0) return cmp
    return item.options.indexOf(a) - item.options.indexOf(b)
  })

  const save = (next: Set<string>, customOrder?: string[]) => {
    const baseOrder = customOrder ?? orderedOptions
    const nextList = baseOrder.filter((o) => next.has(o))
    set.mutate({ key: item.key, value: nextList })
  }

  const toggle = (id: string, on: boolean) => {
    set.mutate({
      key: item.key,
      value: (current: unknown) => {
        const next = new Set(Array.isArray(current) ? (current as string[]) : [])
        if (on) next.add(id)
        else next.delete(id)
        return orderedOptions.filter((option) => next.has(option))
      },
    })
  }

  // Split patrol vs farm; gather routes have their own left-nav page and never enter this list.
  const farmOptions = orderedOptions.filter((id) => isFarmRoute(byId.get(id)))
  const allPatrolOptions = orderedOptions.filter((id) => !isFarmRoute(byId.get(id)) && !isGatherRoute(byId.get(id)))
  const hasQuickScan = allPatrolOptions.some(isQuickScanId)
  const patrolOptions = hasQuickScan
    ? allPatrolOptions.filter((id) => {
        if (quickScanOn) return !isClassicStandardId(id)
        return !isQuickScanId(id)
      })
    : allPatrolOptions
  const purposeOptions = purpose === 'farm' ? farmOptions : patrolOptions

  const visiblePurposeOptions = purposeOptions.filter((id) => !hiddenSet.has(id))
  const hiddenPurposeOptions = purposeOptions.filter((id) => hiddenSet.has(id))

  const visibleOptions = visiblePurposeOptions
  const visibleSet = new Set(visibleOptions)
  const validSelected = selectedList.filter((id) => item.options.includes(id))
  const hiddenOrOtherSelected = validSelected.filter((id) => !visibleSet.has(id))

  // 始终按文件夹分组折叠展示（默认未分组 + 各自定义文件夹），每个分组头部自带独立「全选/全不选」
  const groups: { key: string; label: string; isCustom: boolean; ids: string[] }[] = []
  const defIds = visiblePurposeOptions.filter((id) => !folderOf(id))
  if (defIds.length > 0 || folders.length === 0) {
    groups.push({
      key: DEFAULT_FOLDER_KEY,
      label: folders.length > 0 ? '默认（未分组）' : '默认线路',
      isCustom: false,
      ids: defIds,
    })
  }
  for (const fname of folders) {
    groups.push({ key: fname, label: fname, isCustom: true, ids: visiblePurposeOptions.filter((id) => folderOf(id) === fname) })
  }

  const handleCreateFolder = async () => {
    const clean = newFolderName.trim()
    if (!clean || folderBusy) return
    setFolderError('')
    try {
      await folderManage.mutateAsync({ action: 'create', name: clean })
      setNewFolderName('')
      setNewFolderOpen(false)
      setActiveFolder(clean)
      setCollapsedFolders((prev) => ({ ...prev, [clean]: false }))
    } catch (err) {
      setFolderError(err instanceof Error ? err.message : '新建文件夹失败')
    }
  }

  const handleRenameFolder = async (oldName: string) => {
    const clean = renameValue.trim()
    if (!clean || folderBusy) return
    if (clean === oldName) {
      setRenamingFolder(null)
      return
    }
    setFolderError('')
    try {
      await folderManage.mutateAsync({ action: 'rename', name: oldName, new_name: clean })
      if (activeFolder === oldName) setActiveFolder(clean)
      setRenamingFolder(null)
      setRenameValue('')
    } catch (err) {
      setFolderError(err instanceof Error ? err.message : '重命名文件夹失败')
    }
  }

  const handleDeleteFolder = async (folderName: string, deleteRoutes: boolean) => {
    if (folderBusy) return
    const msg = deleteRoutes
      ? `确定删除文件夹「${folderName}」及其中的所有线路？自定义线路不可恢复，默认线路可通过线路页「恢复全部默认线路」找回。`
      : `确定删除文件夹「${folderName}」？文件夹内的线路会保留并移回「默认（未分组）」。`
    if (!(await confirmAction(msg))) return
    setFolderError('')
    try {
      await folderManage.mutateAsync({ action: 'delete', name: folderName, delete_routes: deleteRoutes })
      if (activeFolder === folderName) setActiveFolder('__all__')
    } catch (err) {
      setFolderError(err instanceof Error ? err.message : '删除文件夹失败')
    }
  }

  const handleAssignRouteFolder = async (routeId: string, targetFolder: string) => {
    if (folderBusy) return
    setFolderError('')
    try {
      await folderAssign.mutateAsync({ route_ids: [routeId], folder: targetFolder.trim() })
      setMoveRouteId(null)
      setMoveNewFolder('')
    } catch (err) {
      setFolderError(err instanceof Error ? err.message : '移动线路失败')
    }
  }

  const moveRoute = (id: string, dir: -1 | 1, scopeList: string[] = visibleOptions) => {
    const visIdx = scopeList.indexOf(id)
    const targetIdx = visIdx + dir
    if (visIdx < 0 || targetIdx < 0 || targetIdx >= scopeList.length) return
    const swapId = scopeList[targetIdx]
    const nextOrder = [...orderedOptions]
    const posA = nextOrder.indexOf(id)
    const posB = nextOrder.indexOf(swapId)
    if (posA < 0 || posB < 0) return
    nextOrder[posA] = swapId
    nextOrder[posB] = id
    updateMapPrefs((prev) => ({ ...prev, order: nextOrder }))
    // Also re-save selected order if either route is selected
    if (selected.has(id) || selected.has(swapId)) {
      save(selected, nextOrder)
    }
  }

  const hideRoute = (id: string) => {
    updateMapPrefs((prev) => ({
      ...prev,
      hidden: prev.hidden.includes(id) ? prev.hidden : [...prev.hidden, id],
    }))
    if (selected.has(id)) {
      const next = new Set(selected)
      next.delete(id)
      save(next)
    }
  }

  const unhideRoute = (id: string) => {
    updateMapPrefs((prev) => ({
      ...prev,
      hidden: prev.hidden.filter((x) => x !== id),
    }))
  }

  const unhideAllInTab = () => {
    const toRestore = new Set(hiddenPurposeOptions)
    updateMapPrefs((prev) => ({
      ...prev,
      hidden: prev.hidden.filter((x) => !toRestore.has(x)),
    }))
    setShowHidden(false)
  }

  return (
    <section className="mt-5 first:mt-0">
      {topSlot && <div className="mb-2.5 border-b border-border/50 pb-2.5">{topSlot}</div>}

      {/* 线路列表标题与新建文件夹栏 */}
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium text-muted-foreground">
          {purpose === 'farm' ? '刷闪线路分组' : '巡航线路分组'}（{visiblePurposeOptions.length}）
        </span>
        {!locked && !readonlyRoutes && (
          <Popover open={newFolderOpen} onOpenChange={setNewFolderOpen}>
            <PopoverTrigger asChild>
              <button
                type="button"
                title="新建线路库"
                aria-label="新建线路库"
                className="inline-flex h-6 shrink-0 items-center gap-1 rounded-md border border-dashed border-border/70 px-2 text-[11px] text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary"
              >
                <Plus className="size-3.5" />
                <span>新建文件夹</span>
              </button>
            </PopoverTrigger>
            <PopoverContent align="end" className="w-60 space-y-2 p-2.5">
              <div className="text-xs font-medium">新建线路文件夹</div>
              <Input
                value={newFolderName}
                onChange={(e) => setNewFolderName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void handleCreateFolder()
                }}
                maxLength={60}
                placeholder="例如：群友A快扫、自用"
                className="h-7 text-xs"
              />
              <div className="flex justify-end gap-1.5">
                <Button size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => setNewFolderOpen(false)}>
                  取消
                </Button>
                <Button
                  size="sm"
                  className="h-6 px-2.5 text-[11px]"
                  disabled={!newFolderName.trim() || folderBusy}
                  onClick={() => void handleCreateFolder()}
                >
                  创建
                </Button>
              </div>
            </PopoverContent>
          </Popover>
        )}
      </div>

      {folderError && (
        <p role="alert" className="mb-2 rounded-lg border border-destructive/30 bg-destructive/10 px-2.5 py-1.5 text-xs text-destructive">
          {folderError}
        </p>
      )}

      {(() => {
        const allMapSel = schema.data?.map_route_selections ?? {}
        const otherMapTotal = Object.entries(allMapSel).reduce(
          (acc, [mid, rids]) => (mid !== activeMapId && Array.isArray(rids) ? acc + rids.length : acc),
          0,
        )
        if (otherMapTotal <= 0) return null
        return (
          <div
            role="status"
            className="mb-2 flex items-center justify-between gap-2 rounded-lg border border-primary/35 bg-primary/10 px-2.5 py-1.5 text-xs text-primary"
          >
            <span>另有 {otherMapTotal} 条非当前地图线路处于勾选状态</span>
            {!locked && (
              <button
                type="button"
                onClick={() => set.mutate({ key: '_多图巡航航线', value: validSelected.length ? { [activeMapId]: validSelected } : {} })}
                className="shrink-0 rounded bg-primary/20 px-1.5 py-0.5 text-[11px] font-medium hover:bg-primary/30"
              >
                仅保留当前
              </button>
            )}
          </div>
        )
      })()}

      {hiddenOrOtherSelected.length > 0 && (
        <div
          role="status"
          className="mb-2 flex items-center justify-between gap-2 rounded-lg border border-warning/35 bg-warning/10 px-2.5 py-1.5 text-xs text-warning"
        >
          <span>另有 {hiddenOrOtherSelected.length} 条非当前列表线路处于勾选状态</span>
          {!locked && (
            <button
              type="button"
              onClick={() => save(new Set(validSelected.filter((id) => visibleSet.has(id))))}
              className="shrink-0 rounded bg-warning/20 px-1.5 py-0.5 text-[11px] font-medium hover:bg-warning/30"
            >
              仅保留当前
            </button>
          )}
        </div>
      )}

      {schema.data?.route_options_error && (
        <p role="alert" className="mb-2 rounded-lg border border-destructive/30 bg-destructive/10 px-2.5 py-1.5 text-xs text-destructive">
          航线选项读取失败：{schema.data.route_options_error}
        </p>
      )}
      {[...selected].some((id) => !item.options.includes(id)) && (
        <p role="alert" className="mb-2 rounded-lg border border-warning/30 bg-warning/10 px-2.5 py-1.5 text-xs text-warning">
          已选航线不在当前库中，请重新选择。
        </p>
      )}
      {set.error && (
        <p role="alert" className="mb-2 rounded-lg border border-destructive/30 bg-destructive/10 px-2.5 py-1.5 text-xs text-destructive">
          航线选择保存失败：{set.error.message}
        </p>
      )}

      {(() => {
        const renderRouteCard = (id: string, idx: number, scopeList: string[]) => {
          const route = byId.get(id)
          const on = selected.has(id)
          const status = on && purpose === 'patrol' && todayStatus ? todayStatus[id] ?? 'unrun' : null
          const name = route?.name.replace(/^\d+\s*·\s*/, '') ?? '未保存的航线'
          const shortId = shortRouteId(id)
          const duration = route?.input_track?.duration
          const curFolder = folderOf(id)
          return (
            <div
              key={id}
              onMouseEnter={() => setHoverRoute(id)}
              className={cn(
                'group flex flex-col gap-1 rounded-xl border px-3 py-2 transition-all',
                on
                  ? 'border-primary/35 bg-primary/[0.06] shadow-[0_1px_2px_rgba(0,0,0,0.03)]'
                  : 'border-border/50 bg-card/40 hover:border-border hover:bg-muted/50',
              )}
            >
              <div className="flex min-w-0 items-center gap-1.5">
                <label className={cn('flex min-w-0 flex-1 items-center gap-1.5', locked ? 'cursor-default' : 'cursor-pointer')}>
                  <Checkbox checked={on} disabled={locked} onCheckedChange={(v) => toggle(id, v === true)} />
                  <span className={cn('min-w-0 flex-1 truncate text-[13px] font-medium', !route && 'text-muted-foreground')}>{name}</span>
                </label>
                <RoutePurposeBadge route={route} />
                <RecordedRouteBadge route={route} />
                {!locked && (
                  <div className="flex shrink-0 items-center gap-0.5 opacity-60 transition-opacity group-hover:opacity-100">
                    {!readonlyRoutes && route && (
                      <Popover
                        open={moveRouteId === id}
                        onOpenChange={(open) => {
                          setMoveRouteId(open ? id : null)
                          if (!open) setMoveNewFolder('')
                        }}
                      >
                        <PopoverTrigger asChild>
                          <button
                            type="button"
                            title={curFolder ? `移动文件夹（当前：${curFolder}）` : '移动到文件夹'}
                            className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                          >
                            <FolderInput className="size-3" />
                          </button>
                        </PopoverTrigger>
                        <PopoverContent align="end" className="w-56 space-y-1.5 p-2">
                          <div className="px-1 text-[11px] font-medium text-muted-foreground">移动到文件夹</div>
                          <div className="flex max-h-40 flex-col gap-0.5 overflow-y-auto">
                            <button
                              type="button"
                              disabled={!curFolder || folderBusy}
                              onClick={() => void handleAssignRouteFolder(id, '')}
                              className={cn(
                                'flex items-center justify-between rounded-md px-2 py-1 text-left text-xs transition-colors',
                                !curFolder ? 'bg-primary/10 font-medium text-primary' : 'hover:bg-muted',
                              )}
                            >
                              <span>默认（未分组）</span>
                              {!curFolder && <span className="text-[10px]">当前</span>}
                            </button>
                            {folders.map((fname) => (
                              <button
                                key={fname}
                                type="button"
                                disabled={curFolder === fname || folderBusy}
                                onClick={() => void handleAssignRouteFolder(id, fname)}
                                className={cn(
                                  'flex items-center justify-between gap-2 rounded-md px-2 py-1 text-left text-xs transition-colors',
                                  curFolder === fname ? 'bg-primary/10 font-medium text-primary' : 'hover:bg-muted',
                                )}
                              >
                                <span className="truncate">{fname}</span>
                                {curFolder === fname && <span className="shrink-0 text-[10px]">当前</span>}
                              </button>
                            ))}
                          </div>
                          <div className="flex items-center gap-1 border-t pt-1.5">
                            <Input
                              value={moveNewFolder}
                              onChange={(e) => setMoveNewFolder(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter' && moveNewFolder.trim()) {
                                  void handleAssignRouteFolder(id, moveNewFolder.trim())
                                }
                              }}
                              maxLength={60}
                              placeholder="新建并移入…"
                              className="h-6 min-w-0 flex-1 text-[11px]"
                            />
                            <Button
                              size="sm"
                              className="h-6 shrink-0 px-2 text-[11px]"
                              disabled={!moveNewFolder.trim() || folderBusy}
                              onClick={() => void handleAssignRouteFolder(id, moveNewFolder.trim())}
                            >
                              移入
                            </Button>
                          </div>
                        </PopoverContent>
                      </Popover>
                    )}
                    <button
                      type="button"
                      title="上移"
                      disabled={idx === 0}
                      onClick={() => moveRoute(id, -1, scopeList)}
                      className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-25"
                    >
                      <ArrowUp className="size-3" />
                    </button>
                    <button
                      type="button"
                      title="下移"
                      disabled={idx === scopeList.length - 1}
                      onClick={() => moveRoute(id, 1, scopeList)}
                      className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-25"
                    >
                      <ArrowDown className="size-3" />
                    </button>
                    <button
                      type="button"
                      title="隐藏此航线"
                      onClick={() => hideRoute(id)}
                      className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                    >
                      <EyeOff className="size-3" />
                    </button>
                  </div>
                )}
              </div>
              <div className="relative flex items-center gap-1.5 pl-6 text-[11px] text-muted-foreground tabular-nums">
                {status && (
                  <span
                    role="img"
                    aria-label={status === 'failed' ? '今日异常' : status === 'complete' ? '今日正常完成' : '今日未跑'}
                    className={cn(
                      'absolute left-0.5 size-3 rounded-full',
                      status === 'failed' ? 'bg-red-500' : status === 'complete' ? 'bg-green-600' : 'border-2 border-green-600',
                    )}
                  />
                )}
                <span title={`完整编号：${id}`} className="rounded bg-muted/80 px-1.5 py-px font-mono text-[10px] text-muted-foreground">
                  {shortId}
                </span>
                {route?.fingerprint && (
                  <span
                    title={`路线内容指纹：#${route.fingerprint}（与 APAP线路库一致即表示同一版本）`}
                    className="rounded bg-primary/10 px-1.5 py-px font-mono text-[10px] font-medium text-primary"
                  >
                    #{route.fingerprint}
                  </span>
                )}
                <span>·</span>
                <span>{route ? `${route.waypoints.length} 点` : '—'}</span>
                {typeof duration === 'number' && duration > 0 && (
                  <>
                    <span>·</span>
                    <span>{duration >= 60 ? `${Math.floor(duration / 60)}分${Math.round(duration % 60)}秒` : `${Math.round(duration)}秒`}</span>
                  </>
                )}
              </div>
            </div>
          )
        }

        // 始终按文件夹分组折叠展示（默认线路/未分组 + 各自定义文件夹）
        if (!groups.length) {
          return (
            <p className="rounded-xl border border-dashed border-border/60 bg-muted/20 px-3 py-4 text-center text-xs text-muted-foreground">
              {purpose === 'farm' ? '暂无刷闪线路' : '暂无符合筛选条件的线路'}
            </p>
          )
        }

        return (
          <div className="flex flex-col gap-2" onMouseLeave={() => setHoverRoute(null)}>
            {groups.map((grp) => {
              const selectedInGrp = grp.ids.filter((id) => selected.has(id)).length
              const isRenaming = grp.isCustom && renamingFolder === grp.label
              const isCollapsed = collapsedFolders[grp.key] === true
              const grpSet = new Set(grp.ids)
              return (
                <div key={grp.key} className="rounded-xl border border-border/60 bg-muted/15 p-1.5">
                  <div className="flex items-center gap-1 px-1 py-0.5">
                    <button
                      type="button"
                      onClick={() =>
                        !isRenaming &&
                        setCollapsedFolders((prev) => ({ ...prev, [grp.key]: !prev[grp.key] }))
                      }
                      aria-expanded={!isCollapsed}
                      className="flex min-w-0 flex-1 items-center gap-1 text-left text-xs font-medium text-foreground"
                    >
                      {isCollapsed ? (
                        <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />
                      ) : (
                        <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
                      )}
                      <FolderOpen className="size-3.5 shrink-0 text-primary" />
                      {!isRenaming && <span className="truncate">{grp.label}</span>}
                    </button>
                    {isRenaming ? (
                      <div className="flex flex-1 items-center gap-1">
                        <Input
                          value={renameValue}
                          onChange={(e) => setRenameValue(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') void handleRenameFolder(grp.label)
                            if (e.key === 'Escape') setRenamingFolder(null)
                          }}
                          maxLength={60}
                          className="h-6 min-w-0 flex-1 text-xs"
                        />
                        <Button size="sm" className="h-6 px-2 text-[11px]" onClick={() => void handleRenameFolder(grp.label)}>
                          保存
                        </Button>
                        <Button size="sm" variant="ghost" className="h-6 px-1.5 text-[11px]" onClick={() => setRenamingFolder(null)}>
                          取消
                        </Button>
                      </div>
                    ) : (
                      <>
                        <span className="shrink-0 rounded bg-muted/80 px-1.5 py-px text-[10px] text-muted-foreground tabular-nums">
                          {selectedInGrp}/{grp.ids.length}
                        </span>
                        {!locked && !following && (
                          <>
                            <Button
                              size="sm"
                              variant="ghost"
                              className="h-6 shrink-0 px-1.5 text-[10px]"
                              disabled={!grp.ids.length || selectedInGrp === grp.ids.length}
                              onClick={() => save(new Set([...selected, ...grp.ids]))}
                            >
                              全选
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              className="h-6 shrink-0 px-1.5 text-[10px]"
                              disabled={selectedInGrp === 0}
                              onClick={() => save(new Set([...selected].filter((id) => !grpSet.has(id))))}
                            >
                              全不选
                            </Button>
                          </>
                        )}
                        {grp.isCustom && !locked && !readonlyRoutes && (
                          <Popover>
                            <PopoverTrigger asChild>
                              <button
                                type="button"
                                title="管理文件夹"
                                className="shrink-0 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                              >
                                <Ellipsis className="size-3.5" />
                              </button>
                            </PopoverTrigger>
                            <PopoverContent align="end" className="w-48 space-y-0.5 p-1.5">
                              <Button
                                size="sm"
                                variant="ghost"
                                className="h-7 w-full justify-start gap-1.5 px-2 text-xs"
                                onClick={() => {
                                  setRenamingFolder(grp.label)
                                  setRenameValue(grp.label)
                                }}
                              >
                                <Pencil className="size-3" />
                                重命名文件夹
                              </Button>
                              <Button
                                size="sm"
                                variant="ghost"
                                className="h-7 w-full justify-start gap-1.5 px-2 text-xs"
                                onClick={() => void handleDeleteFolder(grp.label, false)}
                              >
                                <Trash2 className="size-3 text-muted-foreground" />
                                仅删除文件夹
                              </Button>
                              <Button
                                size="sm"
                                variant="ghost"
                                className="h-7 w-full justify-start gap-1.5 px-2 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
                                onClick={() => void handleDeleteFolder(grp.label, true)}
                              >
                                <Trash2 className="size-3" />
                                删除文件夹及夹内线路
                              </Button>
                            </PopoverContent>
                          </Popover>
                        )}
                      </>
                    )}
                  </div>
                  {!isCollapsed && (
                    <div className="mt-1.5 flex flex-col gap-1.5">
                      {grp.ids.length === 0 ? (
                        <p className="rounded-lg border border-dashed border-border/50 px-2.5 py-2 text-center text-[11px] text-muted-foreground">
                          文件夹暂无匹配线路（可在线路右侧点击移动图标加入）
                        </p>
                      ) : (
                        grp.ids.map((id, idx) => renderRouteCard(id, idx, grp.ids))
                      )}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )
      })()}

      {hiddenPurposeOptions.length > 0 && (
        <div className="mt-2.5 rounded-xl border border-border/50 bg-muted/20 px-2.5 py-2 text-xs">
          <div className="flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => setShowHidden((v) => !v)}
              className="flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground hover:text-foreground"
            >
              <Eye className="size-3" />
              <span>已隐藏 {hiddenPurposeOptions.length} 条航线（{showHidden ? '收起' : '展开'}）</span>
            </button>
            {!locked && (
              <button
                type="button"
                onClick={unhideAllInTab}
                className="text-[11px] text-primary hover:underline"
              >
                全部恢复
              </button>
            )}
          </div>
          {showHidden && (
            <div className="mt-2 flex flex-col gap-1">
              {hiddenPurposeOptions.map((id) => {
                const route = byId.get(id)
                const name = route?.name.replace(/^\d+\s*·\s*/, '') ?? id
                return (
                  <div key={id} className="flex items-center justify-between gap-2 rounded-lg bg-card/50 px-2 py-1 text-[11px]">
                    <span className="truncate text-muted-foreground">{name}</span>
                    {!locked && (
                      <button
                        type="button"
                        onClick={() => unhideRoute(id)}
                        className="shrink-0 rounded px-1.5 py-0.5 text-primary hover:bg-primary/10"
                      >
                        恢复
                      </button>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </div>
      )}
    </section>
  )
}
