import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Clock, Crosshair, Image as ImageIcon, MapPin, RefreshCw, Sparkles, Swords, Trash2, X, XCircle } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { api, type ShinyHistoryRecord } from '@/lib/api'
import { confirmAction } from '@/lib/dialogs'
import { mapController } from '@/features/map/controller'
import { formatElapsed } from '@/lib/utils'
import { useUi } from '@/stores/ui'

function formatTime(iso: string): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

function levelLabel(lvl: string): string {
  const s = String(lvl || '').trim().toLowerCase()
  if (/^[1-6]$/.test(s)) return `${s}档`
  if (s === 'high') return '高档'
  if (s === 'low') return '低档'
  return '标准'
}

function channelLabel(ch?: string): string {
  if (ch === 'dual') return '双通道互证'
  if (ch === 'minimap') return '小地图'
  if (ch === 'yolo') return 'YOLO复核'
  return '3D浮标'
}

export function ShinyHistoryPanel() {
  const mapId = useUi((s) => s.mapId)
  const selectedId = useUi((s) => s.selectedShinyRecordId)
  const setSelectedId = useUi((s) => s.setSelectedShinyRecordId)
  const qc = useQueryClient()
  const [onlyCurrentMap, setOnlyCurrentMap] = useState(true)
  const [previewRecord, setPreviewRecord] = useState<ShinyHistoryRecord | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)

  const queryKey = ['shiny-workshop-history', onlyCurrentMap ? mapId : 'all'] as const
  const historyQ = useQuery({
    queryKey,
    queryFn: () => api.shinyWorkshopHistory(onlyCurrentMap ? mapId : undefined),
    refetchInterval: 8_000,
    staleTime: 3_000,
  })
  const records = historyQ.data?.records ?? []

  useEffect(() => {
    if (!selectedId || records.length === 0) return
    const el = document.querySelector(`[data-shiny-record-id="${CSS.escape(selectedId)}"]`)
    if (el && 'scrollIntoView' in el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    }
  }, [selectedId, records.length])

  const locate = (rec: ShinyHistoryRecord) => {
    setSelectedId(rec.id)
    if (rec.map_id && rec.map_id !== mapId) {
      useUi.getState().setMapId(rec.map_id)
    }
    if (Array.isArray(rec.position) && rec.position.length >= 2) {
      mapController.flyTo(rec.position[0], rec.position[1])
    }
  }

  const removeOne = async (rec: ShinyHistoryRecord) => {
    setBusyId(rec.id)
    try {
      await api.shinyWorkshopHistoryDelete(rec.id, onlyCurrentMap ? mapId : undefined)
      if (selectedId === rec.id) setSelectedId(null)
      await qc.invalidateQueries({ queryKey: ['shiny-workshop-history'] })
    } finally {
      setBusyId(null)
    }
  }

  const markReview = async (rec: ShinyHistoryRecord, next: '' | 'captured' | 'false_positive') => {
    setBusyId(rec.id)
    try {
      const target = rec.review_status === next ? '' : next
      await api.shinyWorkshopHistoryReview(rec.id, target, onlyCurrentMap ? mapId : undefined)
      await qc.invalidateQueries({ queryKey: ['shiny-workshop-history'] })
    } finally {
      setBusyId(null)
    }
  }

  const clearAll = async () => {
    const scopeText = onlyCurrentMap ? '当前地图' : '全部地图'
    const ok = await confirmAction(`确定清空${scopeText}的 ${records.length} 条遇闪历史记录及截图吗？`, {
      title: '清空遇闪记录',
      confirmText: '确认清空',
    })
    if (!ok) return
    setBusyId('__clear__')
    try {
      await api.shinyWorkshopHistoryClear(onlyCurrentMap ? mapId : undefined)
      setSelectedId(null)
      await qc.invalidateQueries({ queryKey: ['shiny-workshop-history'] })
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* 顶部筛选与操作条 */}
      <div className="flex shrink-0 items-center justify-between gap-1.5 border-b bg-muted/15 px-3 py-1.5 text-xs">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            className={`rounded-md px-2 py-0.5 text-[11px] font-medium transition ${
              onlyCurrentMap ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300' : 'text-muted-foreground hover:bg-muted'
            }`}
            onClick={() => setOnlyCurrentMap(true)}
          >
            当前地图
          </button>
          <button
            type="button"
            className={`rounded-md px-2 py-0.5 text-[11px] font-medium transition ${
              !onlyCurrentMap ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300' : 'text-muted-foreground hover:bg-muted'
            }`}
            onClick={() => setOnlyCurrentMap(false)}
          >
            全部地图
          </button>
          <span className="rounded bg-muted px-1.5 py-px font-mono text-[10px] text-muted-foreground">
            {records.length} 条
          </span>
        </div>
        <div className="flex items-center gap-1">
          <Button
            size="icon-sm"
            variant="ghost"
            className="size-6"
            title="刷新遇闪记录"
            disabled={historyQ.isFetching}
            onClick={() => void historyQ.refetch()}
          >
            <RefreshCw className={`size-3 ${historyQ.isFetching ? 'animate-spin' : ''}`} />
          </Button>
          {records.length > 0 && (
            <Button
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[11px] text-destructive hover:bg-destructive/10 hover:text-destructive"
              disabled={busyId === '__clear__'}
              onClick={() => void clearAll()}
            >
              清空
            </Button>
          )}
        </div>
      </div>

      {/* 历史记录卡片列表 */}
      <div className="min-h-0 flex-1 space-y-2 overflow-y-auto p-3">
        {historyQ.isLoading ? (
          <div className="py-12 text-center text-xs text-muted-foreground">正在加载遇闪历史记录…</div>
        ) : records.length === 0 ? (
          <div className="flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed bg-muted/15 px-4 py-10 text-center">
            <Sparkles className="size-6 text-amber-500/70" />
            <p className="text-xs font-medium text-foreground">暂无遇闪历史记录</p>
            <p className="max-w-[260px] text-[11px] leading-relaxed text-muted-foreground">
              刷闪过程中检测到特殊奇波 3D 浮标时，会自动截取现场画面、标记当时角色位置、播放提示音并传回线路起点停机，记录会显示在这里。
            </p>
          </div>
        ) : (
          records.map((rec) => {
            const active = selectedId === rec.id
            const imgSrc = rec.image_url || (rec.image ? api.shinyWorkshopHistoryImageUrl(rec.image) : '')
            return (
              <div
                key={rec.id}
                data-shiny-record-id={rec.id}
                className={`group rounded-xl border p-2.5 transition ${
                  active
                    ? 'border-amber-500/70 bg-amber-500/10 shadow-sm'
                    : 'border-border bg-card hover:border-amber-500/40 hover:bg-muted/20'
                }`}
              >
                <div className="flex gap-2.5">
                  {/* 遇闪截图缩略图（点击放大） */}
                  <button
                    type="button"
                    className="relative h-20 w-32 shrink-0 overflow-hidden rounded-lg border bg-muted/40"
                    title={imgSrc ? '点击查看大图' : '无截图'}
                    disabled={!imgSrc}
                    onClick={() => imgSrc && setPreviewRecord(rec)}
                  >
                    {imgSrc ? (
                      <img
                        src={imgSrc}
                        alt="遇闪现场截图"
                        loading="lazy"
                        className="h-full w-full object-cover transition group-hover:scale-[1.03]"
                      />
                    ) : (
                      <div className="grid h-full w-full place-items-center text-muted-foreground">
                        <ImageIcon className="size-4 opacity-50" />
                      </div>
                    )}
                    <span className="absolute bottom-1 left-1 rounded bg-black/65 px-1 py-px text-[9px] font-medium text-amber-300">
                      {levelLabel(rec.buoy_level)} · {channelLabel(rec.channel)}
                    </span>
                    {typeof rec.ocr_distance_m === 'number' && (
                      <span className="absolute right-1 top-1 rounded bg-black/65 px-1 py-px font-mono text-[9px] text-sky-300">
                        {rec.ocr_distance_m}m
                      </span>
                    )}
                  </button>

                  {/* 概要信息 */}
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex items-start justify-between gap-1">
                      <button
                        type="button"
                        className="min-w-0 flex-1 text-left"
                        onClick={() => locate(rec)}
                      >
                        <div className="flex items-center gap-1.5">
                          <span className="truncate text-xs font-semibold text-foreground">
                            {rec.route_name || rec.route_id || '刷闪线路'}
                          </span>
                          {rec.review_status === 'captured' && (
                            <span className="shrink-0 rounded bg-emerald-500/15 px-1 py-px text-[9px] font-medium text-emerald-600 dark:text-emerald-400">
                              已捕获
                            </span>
                          )}
                          {rec.review_status === 'false_positive' && (
                            <span className="shrink-0 rounded bg-rose-500/15 px-1 py-px text-[9px] font-medium text-rose-600 dark:text-rose-400">
                              误报
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 text-[10px] text-muted-foreground">
                          {formatTime(rec.timestamp)}
                        </div>
                      </button>
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        className="size-6 shrink-0 text-muted-foreground hover:text-destructive"
                        title="删除该条记录与截图"
                        disabled={busyId === rec.id}
                        onClick={() => void removeOne(rec)}
                      >
                        <Trash2 className="size-3" />
                      </Button>
                    </div>

                    {rec.detail && (
                      <p className="line-clamp-2 text-[11px] leading-snug text-amber-700 dark:text-amber-300">
                        {rec.detail}
                      </p>
                    )}

                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[10px] text-muted-foreground">
                      <span className="inline-flex items-center gap-0.5">
                        <Clock className="size-2.5" />
                        {formatElapsed(rec.elapsed_s || 0)}
                      </span>
                      <span className="inline-flex items-center gap-0.5">
                        <Swords className="size-2.5" />
                        {rec.fights ?? 0} 次战斗
                      </span>
                      <span
                        className={
                          rec.action === 'avoid_route'
                            ? 'text-sky-600 dark:text-sky-400'
                            : rec.tp_return_ok
                              ? 'text-emerald-600 dark:text-emerald-400'
                              : 'text-amber-600 dark:text-amber-400'
                        }
                      >
                        {rec.action === 'avoid_route'
                          ? '已回避本线切下一线'
                          : rec.tp_return_ok
                            ? `已传回${rec.tp_name ? `「${rec.tp_name}」` : '起点'}`
                            : '已停机（未自动回城）'}
                      </span>
                    </div>
                  </div>
                </div>

                {/* 底部位置定位与人工复核栏 */}
                <div className="mt-2 flex flex-wrap items-center justify-between gap-1.5 border-t border-border/50 pt-1.5 text-[11px]">
                  <span className="inline-flex items-center gap-1 font-mono text-[10px] text-muted-foreground">
                    <MapPin className="size-3 text-amber-500" />
                    ({rec.position?.[0]?.toFixed?.(1) ?? '—'}, {rec.position?.[1]?.toFixed?.(1) ?? '—'})
                  </span>
                  <div className="flex items-center gap-1">
                    <Button
                      size="sm"
                      variant={rec.review_status === 'captured' ? 'default' : 'outline'}
                      className="h-6 gap-0.5 px-1.5 text-[10px]"
                      disabled={busyId === rec.id}
                      onClick={() => void markReview(rec, 'captured')}
                    >
                      <Check className="size-2.5" />
                      已捕获
                    </Button>
                    <Button
                      size="sm"
                      variant={rec.review_status === 'false_positive' ? 'destructive' : 'outline'}
                      className="h-6 gap-0.5 px-1.5 text-[10px]"
                      disabled={busyId === rec.id}
                      onClick={() => void markReview(rec, 'false_positive')}
                    >
                      <XCircle className="size-2.5" />
                      误报
                    </Button>
                    <Button
                      size="sm"
                      variant={active ? 'default' : 'outline'}
                      className="h-6 gap-1 px-2 text-[10px]"
                      onClick={() => locate(rec)}
                    >
                      <Crosshair className="size-3" />
                      定位
                    </Button>
                  </div>
                </div>
              </div>
            )
          })
        )}
      </div>

      {/* 大图预览弹层 */}
      {previewRecord &&
        createPortal(
          <div
            role="dialog"
            aria-modal="true"
            aria-label="遇闪截图预览"
            className="fixed inset-0 z-[3000] flex items-center justify-center bg-black/75 p-4 backdrop-blur-xs"
            onClick={() => setPreviewRecord(null)}
          >
            <div
              className="relative max-h-[90vh] max-w-[90vw] overflow-hidden rounded-2xl border bg-card shadow-2xl"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-center justify-between gap-3 border-b px-4 py-2.5 text-xs">
                <div className="min-w-0">
                  <span className="font-semibold text-foreground">{previewRecord.route_name}</span>
                  <span className="ml-2 text-muted-foreground">{formatTime(previewRecord.timestamp)}</span>
                  <span className="ml-2 font-mono text-[11px] text-amber-600 dark:text-amber-400">
                    ({previewRecord.position[0].toFixed(1)}, {previewRecord.position[1].toFixed(1)})
                  </span>
                </div>
                <Button size="icon-sm" variant="ghost" onClick={() => setPreviewRecord(null)}>
                  <X className="size-4" />
                </Button>
              </div>
              <img
                src={previewRecord.image_url || api.shinyWorkshopHistoryImageUrl(previewRecord.image)}
                alt="遇闪高清截图"
                className="max-h-[78vh] max-w-[88vw] object-contain"
              />
            </div>
          </div>,
          document.body,
        )}
    </div>
  )
}
