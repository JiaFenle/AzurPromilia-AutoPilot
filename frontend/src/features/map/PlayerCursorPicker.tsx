import { ArrowLeft, Check, ChevronRight, Loader2, Navigation, RefreshCw, Search, Sparkles } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Tip } from '@/components/ui/tooltip'
import { api, kiboCursorSpriteUrl } from '@/lib/api'
import { useUiPreferencesSet } from '@/lib/queries'
import type { KiboCursorItem, KiboCursorVariant } from '@/lib/types'
import { useUi } from '@/stores/ui'

export const BUILTIN_KIBO_CURSORS: readonly KiboCursorItem[] = [
  {
    id: '500185',
    no: 171,
    name: '森彩灵蝶',
    frames: 8,
    width: 768,
    height: 96,
    builtin: true,
    sprite_url: '/api/kibo-cursors/sprite/500185',
    variants: [
      { id: '500185', label: '原色', frames: 8, sprite_url: '/api/kibo-cursors/sprite/500185' },
      { id: 'ys500185', label: '异色1', frames: 8, sprite_url: '/api/kibo-cursors/sprite/ys500185' },
      { id: 'ys2500185', label: '异色2', frames: 8, sprite_url: '/api/kibo-cursors/sprite/ys2500185' },
      { id: 'ys3500185', label: '异色3', frames: 8, sprite_url: '/api/kibo-cursors/sprite/ys3500185' },
    ],
  },
  {
    id: '500360',
    no: 175,
    name: '怯影之翼',
    frames: 8,
    width: 768,
    height: 96,
    builtin: true,
    sprite_url: '/api/kibo-cursors/sprite/500360',
    variants: [
      { id: '500360', label: '原色', frames: 8, sprite_url: '/api/kibo-cursors/sprite/500360' },
      { id: 'ys500360', label: '异色', frames: 8, sprite_url: '/api/kibo-cursors/sprite/ys500360' },
    ],
  },
]

export const isMorphCursorId = (id: string) => id.startsWith('morph_')
export const morphBaseId = (id: string) => (isMorphCursorId(id) ? id.slice(6) : id)

const morphVariantsCache = new Map<string, KiboCursorVariant[]>()
for (const b of BUILTIN_KIBO_CURSORS) {
  if (b.variants && b.variants.length > 1) {
    morphVariantsCache.set(b.id, b.variants)
  }
}

export function getSyncMorphVariants(id: string): KiboCursorVariant[] | null {
  if (!isMorphCursorId(id)) return null
  return morphVariantsCache.get(morphBaseId(id)) ?? null
}

export async function resolveMorphVariants(id: string): Promise<KiboCursorVariant[]> {
  const baseId = morphBaseId(id)
  const cached = morphVariantsCache.get(baseId)
  if (cached && cached.length > 0) return cached
  try {
    const res = await api.kiboCursorCatalog(false)
    for (const item of res.items ?? []) {
      if (item.variants && item.variants.length > 1) {
        morphVariantsCache.set(item.id, item.variants)
      }
    }
    const found = morphVariantsCache.get(baseId)
    if (found && found.length > 0) return found
  } catch {
    // fallback to base sprite
  }
  return [{ id: baseId, label: '原色', frames: 8, sprite_url: kiboCursorSpriteUrl(baseId) }]
}

export function attachMorphLayerAnimations(elements: HTMLElement[], stepMs = 2400): Animation[] {
  const n = elements.length
  if (n <= 1 || typeof elements[0]?.animate !== 'function') return []
  const duration = n * stepMs
  const holdFrac = 0.65
  const fadeFrac = 1 - holdFrac
  const anims: Animation[] = []
  for (let i = 0; i < n; i++) {
    const el = elements[i]
    let keyframes: Keyframe[]
    if (i === 0) {
      keyframes = [
        { offset: 0, opacity: 1 },
        { offset: holdFrac / n, opacity: 1 },
        { offset: 1 / n, opacity: 0 },
        { offset: 1 - fadeFrac / n, opacity: 0 },
        { offset: 1, opacity: 1 },
      ]
    } else {
      const start = Math.max(0, (i - fadeFrac) / n)
      const peakStart = i / n
      const peakEnd = (i + holdFrac) / n
      const end = Math.min(1, (i + 1) / n)
      keyframes = [
        { offset: 0, opacity: 0 },
        { offset: start, opacity: 0 },
        { offset: peakStart, opacity: 1 },
        { offset: peakEnd, opacity: 1 },
        { offset: end, opacity: 0 },
        ...(end < 1 ? [{ offset: 1, opacity: 0 }] : []),
      ]
    }
    anims.push(el.animate(keyframes, { duration, iterations: Infinity, easing: 'ease-in-out' }))
  }
  return anims
}

function baseItemVariants(item: KiboCursorItem): KiboCursorVariant[] {
  if (item.variants && item.variants.length > 0) return item.variants
  return [{ id: item.id, label: '原色', frames: item.frames, sprite_url: item.sprite_url }]
}

function itemVariants(item: KiboCursorItem): KiboCursorVariant[] {
  const base = baseItemVariants(item)
  if (base.length > 1) {
    morphVariantsCache.set(item.id, base)
    if (!base.some((v) => isMorphCursorId(v.id))) {
      return [
        ...base,
        {
          id: `morph_${item.id}`,
          label: '渐变',
          frames: item.frames,
          sprite_url: item.sprite_url,
        },
      ]
    }
  }
  return base
}

export function KiboSpritePreview({
  id,
  frames = 8,
  size = 32,
  className = '',
  variants,
}: {
  id: string
  frames?: number
  size?: number
  className?: string
  variants?: KiboCursorVariant[]
}) {
  const [frameCount, setFrameCount] = useState(frames)
  const [morphVars, setMorphVars] = useState<KiboCursorVariant[] | null>(() => {
    if (!isMorphCursorId(id)) return null
    if (variants && variants.length > 1) return variants.filter((v) => !isMorphCursorId(v.id))
    return getSyncMorphVariants(id)
  })
  const layerRefs = useRef<(HTMLImageElement | null)[]>([])

  useEffect(() => {
    setFrameCount(frames)
  }, [id, frames])

  useEffect(() => {
    if (!isMorphCursorId(id)) {
      setMorphVars(null)
      return
    }
    const provided = variants?.filter((v) => !isMorphCursorId(v.id))
    if (provided && provided.length > 1) {
      setMorphVars(provided)
      return
    }
    const sync = getSyncMorphVariants(id)
    if (sync && sync.length > 1) {
      setMorphVars(sync)
      return
    }
    let cancelled = false
    void resolveMorphVariants(id).then((resolved) => {
      if (!cancelled) setMorphVars(resolved)
    })
    return () => {
      cancelled = true
    }
  }, [id, variants])

  useEffect(() => {
    if (!morphVars || morphVars.length <= 1) return
    const els = layerRefs.current.slice(0, morphVars.length).filter((el): el is HTMLImageElement => Boolean(el))
    if (els.length <= 1) return
    const anims = attachMorphLayerAnimations(els)
    return () => {
      for (const a of anims) a.cancel()
    }
  }, [morphVars])

  const isMorph = isMorphCursorId(id) && morphVars && morphVars.length > 1

  return (
    <span
      className={`kibo-sprite-frame-box shrink-0 ${className}`}
      style={{ width: size, height: size }}
    >
      {isMorph ? (
        morphVars.map((v, idx) => (
          <img
            key={v.id}
            ref={(el) => {
              layerRefs.current[idx] = el
            }}
            src={kiboCursorSpriteUrl(v.id)}
            alt={v.id}
            loading="lazy"
            decoding="async"
            className="kibo-sprite-img kibo-sprite-img--layer"
            style={{ '--kibo-frames': String(frameCount) } as React.CSSProperties}
            onLoad={(e) => {
              const img = e.currentTarget
              if (idx === 0 && img.naturalWidth > 0 && img.naturalHeight > 0) {
                setFrameCount(Math.max(1, Math.round(img.naturalWidth / img.naturalHeight)))
              }
            }}
          />
        ))
      ) : (
        <img
          src={kiboCursorSpriteUrl(morphBaseId(id))}
          alt={id}
          loading="lazy"
          decoding="async"
          className="kibo-sprite-img"
          style={{ '--kibo-frames': String(frameCount) } as React.CSSProperties}
          onLoad={(e) => {
            const img = e.currentTarget
            if (img.naturalWidth > 0 && img.naturalHeight > 0) {
              setFrameCount(Math.max(1, Math.round(img.naturalWidth / img.naturalHeight)))
            }
          }}
        />
      )}
    </span>
  )
}

export function PlayerCursorButton() {
  const cursor = useUi((s) => s.playerCursor)
  const setCursor = useUi((s) => s.setPlayerCursor)
  const write = useUiPreferencesSet()
  const [open, setOpen] = useState(false)
  const [moreOpen, setMoreOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [catalog, setCatalog] = useState<KiboCursorItem[] | null>(null)
  /** 每只奇波当前展示的变体下标（0=原色，1..N=各款异色） */
  const [variantIdx, setVariantIdx] = useState<Record<string, number>>({})

  const loadCatalog = async (refresh = false) => {
    setLoading(true)
    setError(null)
    try {
      const res = await api.kiboCursorCatalog(refresh)
      setCatalog(res.items ?? [])
      if (!res.ok && res.error) setError(res.error)
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载 BWIKI 奇波列表失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (open && moreOpen && catalog === null && !loading) {
      void loadCatalog(false)
    }
  }, [open, moreOpen, catalog, loading])

  const selectCursor = (id: string) => {
    setCursor(id)
    write.mutate({ player_cursor: id })
  }

  const getActiveVariant = (item: KiboCursorItem) => {
    const vars = itemVariants(item)
    const explicit = variantIdx[item.id]
    if (typeof explicit === 'number' && explicit >= 0 && explicit < vars.length) {
      return { variant: vars[explicit], index: explicit, total: vars.length }
    }
    const matchedIdx = vars.findIndex((v) => v.id === cursor)
    if (matchedIdx >= 0) return { variant: vars[matchedIdx], index: matchedIdx, total: vars.length }
    return { variant: vars[0], index: 0, total: vars.length }
  }

  const cycleVariant = (item: KiboCursorItem, e: React.MouseEvent) => {
    e.stopPropagation()
    e.preventDefault()
    const vars = itemVariants(item)
    if (vars.length <= 1) return
    const cur = getActiveVariant(item)
    const nextIdx = (cur.index + 1) % vars.length
    setVariantIdx((prev) => ({ ...prev, [item.id]: nextIdx }))
    const isThisItemEquipped = vars.some((v) => v.id === cursor)
    if (isThisItemEquipped) {
      selectCursor(vars[nextIdx].id)
    }
  }

  const allKnownItems = useMemo(() => {
    const map = new Map<string, KiboCursorItem>()
    for (const b of BUILTIN_KIBO_CURSORS) map.set(b.id, b)
    for (const c of catalog ?? []) map.set(c.id, c)
    return Array.from(map.values())
  }, [catalog])

  const isBuiltinVariant = useMemo(
    () => BUILTIN_KIBO_CURSORS.some((b) => itemVariants(b).some((v) => v.id === cursor)),
    [cursor],
  )

  const activeCustomItem = useMemo(() => {
    if (cursor === 'default' || isBuiltinVariant) return null
    for (const item of allKnownItems) {
      const v = itemVariants(item).find((x) => x.id === cursor)
      if (v) return { item, variant: v }
    }
    return {
      item: {
        id: cursor,
        no: 0,
        name: `奇波 #${cursor}`,
        frames: 8,
        width: 768,
        height: 96,
        builtin: false,
        sprite_url: kiboCursorSpriteUrl(cursor),
      },
      variant: { id: cursor, label: cursor.startsWith('ys') ? '异色' : '原色', frames: 8, sprite_url: kiboCursorSpriteUrl(cursor) },
    }
  }, [cursor, isBuiltinVariant, allKnownItems])

  const filtered = useMemo(() => {
    if (!catalog) return []
    const q = query.trim().toLowerCase()
    if (!q) return catalog
    return catalog.filter(
      (item) =>
        item.name.toLowerCase().includes(q) ||
        String(item.no).toLowerCase().includes(q) ||
        `no.${item.no}`.toLowerCase().includes(q) ||
        item.id.includes(q),
    )
  }, [catalog, query])

  const activeLabel = useMemo(() => {
    if (cursor === 'default') return '默认箭头'
    for (const item of allKnownItems) {
      const v = itemVariants(item).find((x) => x.id === cursor)
      if (v) return `NO.${item.no} ${item.name}${v.label !== '原色' ? ` (${v.label})` : ''}`
    }
    return `奇波 #${cursor}`
  }, [cursor, allKnownItems])

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (!next) {
          setMoreOpen(false)
          setQuery('')
        }
      }}
    >
      <Tip content={`箭头样式：${activeLabel}`} side="left">
        <PopoverTrigger asChild>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="更换地图箭头样式"
            className={cursor !== 'default' ? 'bg-primary/15 text-primary hover:bg-primary/20' : ''}
          >
            {cursor === 'default' ? (
              <Navigation className="size-4" />
            ) : (
              <KiboSpritePreview id={cursor} size={22} />
            )}
          </Button>
        </PopoverTrigger>
      </Tip>

      <PopoverContent
        side="left"
        align="end"
        sideOffset={8}
        className={moreOpen ? 'w-[356px] p-2.5' : 'w-[240px] p-2'}
      >
        {!moreOpen ? (
          <div className="flex flex-col gap-1">
            <div className="flex items-center justify-between px-1.5 py-1 text-xs font-medium text-muted-foreground">
              <span>地图箭头样式</span>
              <span className="text-[11px] opacity-75">像素动图</span>
            </div>

            <button
              type="button"
              onClick={() => selectCursor('default')}
              className={`flex items-center gap-2.5 rounded-lg px-2 py-1.5 text-left text-xs transition-colors ${
                cursor === 'default'
                  ? 'bg-primary/15 text-foreground font-medium'
                  : 'hover:bg-muted text-foreground/90'
              }`}
            >
              <span className="grid size-8 shrink-0 place-items-center rounded-md bg-muted/70">
                <svg viewBox="0 0 24 24" width="20" height="20">
                  <path
                    d="M12 2 L19 21 L12 16.5 L5 21 Z"
                    fill="#f59e0b"
                    stroke="#0b0f14"
                    strokeWidth="1.4"
                    strokeLinejoin="round"
                  />
                </svg>
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate">默认箭头</span>
                <span className="block text-[11px] text-muted-foreground">经典高对比方向指针</span>
              </span>
              {cursor === 'default' && <Check className="size-3.5 shrink-0 text-primary" />}
            </button>

            {BUILTIN_KIBO_CURSORS.map((item) => {
              const { variant, index, total } = getActiveVariant(item)
              const active = cursor === variant.id
              return (
                <div
                  key={item.id}
                  role="button"
                  tabIndex={0}
                  onClick={() => selectCursor(variant.id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      selectCursor(variant.id)
                    }
                  }}
                  className={`flex cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 text-left text-xs transition-colors ${
                    active
                      ? 'bg-primary/15 text-foreground font-medium'
                      : 'hover:bg-muted text-foreground/90'
                  }`}
                >
                  <span className="relative grid size-8 shrink-0 place-items-center rounded-md bg-muted/70">
                    <KiboSpritePreview id={variant.id} frames={variant.frames} size={30} variants={item.variants} />
                    {total > 1 && (
                      <button
                        type="button"
                        title={`切换异色（当前：${variant.label}，共 ${total} 款）`}
                        onClick={(e) => cycleVariant(item, e)}
                        className={`absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full border px-0.5 text-[9px] font-semibold leading-none shadow-sm transition-transform hover:scale-110 ${
                          isMorphCursorId(variant.id)
                            ? 'border-white/75 bg-gradient-to-tr from-sky-400 via-emerald-300 to-amber-300 text-zinc-950'
                            : index > 0
                              ? 'border-amber-400/70 bg-amber-500 text-zinc-950'
                              : 'border-border bg-background/95 text-amber-500 hover:bg-amber-500/15'
                        }`}
                      >
                        {isMorphCursorId(variant.id) ? '渐' : index > 0 ? variant.label.replace('异色', '✦') : '✦'}
                      </button>
                    )}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">
                      {item.name}
                      {index > 0 ? ` · ${variant.label}` : ''}
                    </span>
                    <span className="block text-[11px] text-muted-foreground">NO.{item.no} · 内置</span>
                  </span>
                  {active && <Check className="size-3.5 shrink-0 text-primary" />}
                </div>
              )
            })}

            {activeCustomItem && (
              <div className="flex items-center gap-2.5 rounded-lg bg-primary/15 px-2 py-1.5 text-xs font-medium text-foreground">
                <span className="grid size-8 shrink-0 place-items-center rounded-md bg-muted/70">
                  <KiboSpritePreview id={activeCustomItem.variant.id} frames={activeCustomItem.variant.frames} size={30} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate">
                    {activeCustomItem.item.name}
                    {activeCustomItem.variant.label !== '原色' ? ` · ${activeCustomItem.variant.label}` : ''}
                  </span>
                  <span className="block text-[11px] text-muted-foreground">
                    {activeCustomItem.item.no ? `NO.${activeCustomItem.item.no} · BWIKI` : 'BWIKI 当前使用'}
                  </span>
                </span>
                <Check className="size-3.5 shrink-0 text-primary" />
              </div>
            )}

            <div className="my-1 h-px bg-border" />

            <button
              type="button"
              onClick={() => setMoreOpen(true)}
              className="flex items-center gap-2 rounded-lg px-2 py-1.5 text-xs text-foreground/90 transition-colors hover:bg-muted"
            >
              <Sparkles className="size-3.5 text-primary" />
              <span className="flex-1 text-left">更多奇波…</span>
              <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">BWIKI</span>
              <ChevronRight className="size-3.5 text-muted-foreground" />
            </button>
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            <div className="flex items-center gap-1.5">
              <Button
                variant="ghost"
                size="icon-sm"
                className="size-7 rounded-md"
                aria-label="返回"
                onClick={() => setMoreOpen(false)}
              >
                <ArrowLeft className="size-3.5" />
              </Button>
              <span className="flex-1 text-xs font-medium">
                BWIKI 像素奇波{catalog ? ` (${catalog.length})` : ''}
              </span>
              <Tip content="重新从 BWIKI 拉取">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="size-7 rounded-md"
                  disabled={loading}
                  onClick={() => void loadCatalog(true)}
                >
                  <RefreshCw className={`size-3.5 ${loading ? 'animate-spin' : ''}`} />
                </Button>
              </Tip>
            </div>

            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索奇波名称或编号（如 171）…"
                className="h-8 pl-8 text-xs"
              />
            </div>

            {error && (
              <div className="rounded-md bg-destructive/10 px-2.5 py-1.5 text-[11px] text-destructive">
                {error}
              </div>
            )}

            {loading && !catalog ? (
              <div className="flex h-52 flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
                <Loader2 className="size-5 animate-spin text-primary" />
                <span>正在从 BWIKI 拉取奇波帧动画…</span>
              </div>
            ) : (
              <div className="grid max-h-[300px] grid-cols-4 gap-1.5 overflow-y-auto pr-0.5">
                {filtered.map((item) => {
                  const { variant, index, total } = getActiveVariant(item)
                  const active = cursor === variant.id
                  return (
                    <div
                      key={item.id}
                      role="button"
                      tabIndex={0}
                      title={`NO.${item.no} ${item.name}${index > 0 ? ` (${variant.label})` : ''}`}
                      onClick={() => selectCursor(variant.id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          selectCursor(variant.id)
                        }
                      }}
                      className={`relative flex cursor-pointer flex-col items-center gap-0.5 rounded-lg border p-1.5 text-center transition-colors ${
                        active
                          ? 'border-primary bg-primary/15'
                          : 'border-transparent bg-muted/40 hover:border-border hover:bg-muted'
                      }`}
                    >
                      {total > 1 && (
                        <button
                          type="button"
                          title={`点击切换异色（当前：${variant.label}，共 ${total} 款）`}
                          onClick={(e) => cycleVariant(item, e)}
                          className={`absolute top-1 right-1 z-10 flex h-4 min-w-4 items-center justify-center rounded-full border px-1 text-[9px] font-semibold leading-none shadow-sm transition-transform hover:scale-110 ${
                            isMorphCursorId(variant.id)
                              ? 'border-white/75 bg-gradient-to-tr from-sky-400 via-emerald-300 to-amber-300 text-zinc-950'
                              : index > 0
                                ? 'border-amber-400/70 bg-amber-500 text-zinc-950'
                                : 'border-border bg-background/95 text-amber-500 hover:bg-amber-500/15'
                          }`}
                        >
                          {isMorphCursorId(variant.id) ? '✦渐' : index > 0 ? (total > 3 ? `✦${index}` : '✦') : '✦'}
                        </button>
                      )}
                      <KiboSpritePreview id={variant.id} frames={variant.frames} size={40} variants={item.variants} />
                      <span className="w-full truncate text-[11px] leading-tight text-foreground">
                        {item.name}
                      </span>
                      <span className="text-[10px] leading-none text-muted-foreground">
                        {index > 0 ? variant.label : `NO.${item.no}`}
                      </span>
                    </div>
                  )
                })}
                {!loading && filtered.length === 0 && (
                  <div className="col-span-4 py-10 text-center text-xs text-muted-foreground">
                    没有匹配的奇波
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        <div className="mt-2 border-t border-border/60 pt-1.5 text-center text-[10px] text-muted-foreground/75">
          来自 BWIKI 蓝色星原：旅谣
        </div>
      </PopoverContent>
    </Popover>
  )
}
