import L from 'leaflet'
import type { WorldPoint } from '@/lib/types'
import { compactCoveragePath, paintCoverage, type CoverageBoundary, type CoverageSpec } from './coverage-mask'

/** 视口画布像素预算与 DPR 上限（兼顾清晰度与高分屏开销）。 */
const MAX_CANVAS_PIXELS = 3_500_000
const MAX_DPR = 1.5
/** 连续缩放/拖拽停止后的清晰重绘防抖（ms）。 */
const VIEW_SETTLE_MS = 90
/** 实时增量追加跳过 4 遍描边后，空闲补画描边的防抖时间（ms）。 */
const BORDER_SETTLE_MS = 450

interface TrajSnapshotMeta {
  id: string
  layer: CoverageSpec['layer']
  color: string
  radius: number
  cornerRadius?: number
  pathLens: number[]
  lastPts: (WorldPoint | null)[]
  pulseLen: number
}

function samePoint(a: WorldPoint | null, b: WorldPoint | null) {
  if (a === b) return true
  if (!a || !b) return false
  return a.x === b.x && a.y === b.y
}

function snapshotTrajMeta(spec: CoverageSpec): TrajSnapshotMeta {
  return {
    id: spec.id,
    layer: spec.layer,
    color: spec.color,
    radius: spec.radius,
    cornerRadius: spec.cornerRadius,
    pathLens: spec.paths.map((p) => p.length),
    lastPts: spec.paths.map((p) => (p.length ? p[p.length - 1] : null)),
    pulseLen: spec.pulses?.length ?? 0,
  }
}

function specsSignatureEqual(a: CoverageSpec[], b: CoverageSpec[]) {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) {
    const sa = a[i],
      sb = b[i]
    if (
      sa.id !== sb.id ||
      sa.layer !== sb.layer ||
      sa.color !== sb.color ||
      sa.radius !== sb.radius ||
      sa.cornerRadius !== sb.cornerRadius ||
      sa.paths.length !== sb.paths.length ||
      (sa.pulses?.length ?? 0) !== (sb.pulses?.length ?? 0)
    )
      return false
    for (let j = 0; j < sa.paths.length; j++) {
      const pa = sa.paths[j],
        pb = sb.paths[j]
      if (pa.length !== pb.length) return false
      if (pa.length > 0 && !samePoint(pa[pa.length - 1], pb[pb.length - 1])) return false
    }
  }
  return true
}

/**
 * 常驻 Canvas 覆盖层：
 * 1) 视口原生清晰度绘制（DPR 上限 1.5），拖拽/缩放过程仅做 GPU CSS 变换，停手 90ms 后自动清晰重绘；
 * 2) 静态规划/持久层离屏缓存（baseCanvas），实时轨迹增量追加绘制（trajMask）；
 * 3) 实时高频增量更新跳过 4 遍外描边，空闲 450ms 后自动补回清晰 1px 外描边；
 * 4) 页面最小化/隐藏时暂停重绘，恢复可见自动补齐。
 */
export class CoverageLayer extends L.Layer {
  private canvas = document.createElement('canvas')
  private baseCanvas = document.createElement('canvas')
  private trajMask = document.createElement('canvas')
  private mask = document.createElement('canvas')
  private tint = document.createElement('canvas')
  private mapInstance: L.Map | null = null
  private pending = 0
  private viewTimer: number | null = null
  private borderTimer: number | null = null
  private borderPending = false
  private drawOrigin: L.LatLng | null = null
  private drawZoom = 0
  private drawSize: [number, number] = [0, 0]
  private lastViewKey = ''
  private zoomAnimating = false
  private staticDirty = true
  private hiddenDirty = false
  private prevTrajMeta: TrajSnapshotMeta | null = null
  private specs: CoverageSpec[] = []
  private trajectorySpecs: CoverageSpec[] = []
  private persistentSpecs: CoverageSpec[] = []
  private geometry: CoverageBoundary = { boundary: [], holes: [] }
  private visible: Record<string, boolean> = {}

  private onVisibilityChange = () => {
    if (!document.hidden && this.hiddenDirty) {
      this.hiddenDirty = false
      this.schedule()
    }
  }

  onAdd(map: L.Map): this {
    this.mapInstance = map
    this.canvas.className = 'leaflet-layer leaflet-zoom-animated map-coverage-canvas'
    this.canvas.style.pointerEvents = 'none'
    this.canvas.setAttribute('aria-hidden', 'true')
    const pane = map.getPane('coveragePane') ?? map.createPane('coveragePane')
    pane.style.zIndex = '350'
    pane.style.pointerEvents = 'none'
    pane.appendChild(this.canvas)
    map.on('move zoom', this.followView, this)
    map.on('zoomanim', this.animateZoom, this)
    map.on('zoomend', this.finishZoom, this)
    map.on('moveend viewreset resize', this.scheduleViewSettle, this)
    document.addEventListener('visibilitychange', this.onVisibilityChange)
    this.staticDirty = true
    this.lastViewKey = ''
    this.prevTrajMeta = null
    this.schedule()
    return this
  }
  onRemove(map: L.Map): this {
    map.off('move zoom', this.followView, this)
    map.off('zoomanim', this.animateZoom, this)
    map.off('zoomend', this.finishZoom, this)
    map.off('moveend viewreset resize', this.scheduleViewSettle, this)
    document.removeEventListener('visibilitychange', this.onVisibilityChange)
    cancelAnimationFrame(this.pending)
    this.pending = 0
    this.clearViewTimer()
    this.clearBorderTimer()
    this.canvas.remove()
    this.mapInstance = null
    this.drawOrigin = null
    this.lastViewKey = ''
    this.zoomAnimating = false
    this.staticDirty = true
    this.hiddenDirty = false
    this.prevTrajMeta = null
    this.canvas.width = this.baseCanvas.width = this.trajMask.width = this.mask.width = this.tint.width = 0
    this.canvas.height = this.baseCanvas.height = this.trajMask.height = this.mask.height = this.tint.height = 0
    return this
  }
  setData(specs: CoverageSpec[], geometry: CoverageBoundary) {
    this.specs = specs.map((spec) => ({ ...spec, paths: spec.paths.map(compactCoveragePath) }))
    this.geometry = geometry
    this.staticDirty = true
    this.schedule()
  }
  setTrajectory(specs: CoverageSpec[]) {
    if (specsSignatureEqual(this.trajectorySpecs, specs)) return
    // 线和扫掠直接共用已投影路径；不再次精简出第二种显示形状。
    this.trajectorySpecs = specs
    this.schedule()
  }
  setPersistent(specs: CoverageSpec[]) {
    this.persistentSpecs = specs
    this.staticDirty = true
    this.schedule()
  }
  setVisibility(visible: Record<string, boolean>) {
    this.visible = visible
    this.staticDirty = true
    this.prevTrajMeta = null
    this.schedule()
  }
  private clearViewTimer() {
    if (this.viewTimer !== null) {
      window.clearTimeout(this.viewTimer)
      this.viewTimer = null
    }
  }
  private clearBorderTimer() {
    if (this.borderTimer !== null) {
      window.clearTimeout(this.borderTimer)
      this.borderTimer = null
    }
    this.borderPending = false
  }
  private scheduleViewSettle = () => {
    if (!this.mapInstance) return
    if (!this.drawOrigin) {
      this.schedule()
      return
    }
    this.clearViewTimer()
    this.viewTimer = window.setTimeout(() => {
      this.viewTimer = null
      this.schedule()
    }, VIEW_SETTLE_MS)
  }
  private scheduleBorderSettle() {
    if (this.borderTimer !== null) window.clearTimeout(this.borderTimer)
    this.borderPending = true
    this.borderTimer = window.setTimeout(() => {
      this.borderTimer = null
      if (!this.borderPending) return
      this.borderPending = false
      this.render(true)
    }, BORDER_SETTLE_MS)
  }
  /** 动画帧只变换已有位图；停手后再按当前 DPR 清晰重绘，不在每帧重算覆盖并集。 */
  private followView() {
    const map = this.mapInstance
    if (map && !this.zoomAnimating) this.transform(map.getCenter(), map.getZoom(), true)
  }
  private animateZoom(event: L.ZoomAnimEvent) {
    this.zoomAnimating = true
    this.clearViewTimer()
    this.transform(event.center, event.zoom)
  }
  private finishZoom() {
    this.zoomAnimating = false
    this.scheduleViewSettle()
  }
  private transform(center: L.LatLng, zoom: number, refreshOutside = false) {
    const map = this.mapInstance
    if (!map || !this.drawOrigin) return
    const origin = map
      .project(center, zoom)
      .subtract(map.getSize().divideBy(2))
      .subtract(map.containerPointToLayerPoint([0, 0]))
      .round()
    const offset = map.project(this.drawOrigin, zoom).subtract(origin)
    const scale = map.getZoomScale(zoom, this.drawZoom)
    L.DomUtil.setTransform(this.canvas, offset, scale)
    if (refreshOutside) {
      const focus = map.containerPointToLayerPoint(map.getSize().divideBy(2))
      if (
        focus.x < offset.x + 32 ||
        focus.y < offset.y + 32 ||
        focus.x > offset.x + this.drawSize[0] * scale - 32 ||
        focus.y > offset.y + this.drawSize[1] * scale - 32
      )
        this.schedule()
    }
  }
  private schedule() {
    if (!this.mapInstance) return
    if (typeof document !== 'undefined' && document.hidden) {
      this.hiddenDirty = true
      return
    }
    if (this.pending) return
    this.pending = requestAnimationFrame(() => {
      this.pending = 0
      this.render(false)
    })
  }
  private buildIncrementalDelta(spec: CoverageSpec): CoverageSpec | null {
    const prev = this.prevTrajMeta
    if (
      !prev ||
      prev.id !== spec.id ||
      prev.layer !== spec.layer ||
      prev.color !== spec.color ||
      prev.radius !== spec.radius ||
      prev.cornerRadius !== spec.cornerRadius ||
      spec.cornerRadius ||
      spec.paths.length < prev.pathLens.length ||
      (spec.pulses?.length ?? 0) < prev.pulseLen
    ) {
      return null
    }
    const deltaPaths: WorldPoint[][] = []
    for (let i = 0; i < prev.pathLens.length - 1; i++) {
      const cur = spec.paths[i]
      if (cur.length !== prev.pathLens[i]) return null
      if (cur.length > 0 && !samePoint(cur[cur.length - 1], prev.lastPts[i])) return null
    }
    if (prev.pathLens.length > 0) {
      const lastIdx = prev.pathLens.length - 1
      const prevLen = prev.pathLens[lastIdx]
      const cur = spec.paths[lastIdx]
      if (cur.length < prevLen) return null
      if (cur.length === prevLen) {
        if (prevLen > 0 && !samePoint(cur[prevLen - 1], prev.lastPts[lastIdx])) return null
      } else {
        if (prevLen > 0 && !samePoint(cur[prevLen - 1], prev.lastPts[lastIdx])) return null
        deltaPaths.push(cur.slice(Math.max(0, prevLen - 1)))
      }
    }
    for (let i = prev.pathLens.length; i < spec.paths.length; i++) {
      if (spec.paths[i].length > 0) deltaPaths.push(spec.paths[i])
    }
    const deltaPulses = spec.pulses ? spec.pulses.slice(prev.pulseLen) : undefined
    return { ...spec, paths: deltaPaths, pulses: deltaPulses }
  }
  private render(forceBorder = false) {
    const map = this.mapInstance
    if (!map || this.zoomAnimating) return
    if (typeof document !== 'undefined' && document.hidden) {
      this.hiddenDirty = true
      return
    }
    const size = map.getSize()
    const padding = 96
    const width = size.x + 2 * padding
    const height = size.y + 2 * padding
    const ratio = Math.min(window.devicePixelRatio || 1, MAX_DPR, Math.sqrt(MAX_CANVAS_PIXELS / Math.max(1, width * height)))
    const pixelWidth = Math.max(1, Math.ceil(width * ratio))
    const pixelHeight = Math.max(1, Math.ceil(height * ratio))
    const zoom = map.getZoom()
    const layerTopLeft = map.containerPointToLayerPoint([-padding, -padding])
    const originLatLng = map.containerPointToLatLng([-padding, -padding])
    const viewKey = `${originLatLng.lat.toFixed(4)},${originLatLng.lng.toFixed(4)},${zoom.toFixed(4)},${pixelWidth}x${pixelHeight}`
    const viewChanged = viewKey !== this.lastViewKey

    if (viewChanged) {
      this.lastViewKey = viewKey
      this.drawOrigin = originLatLng
      this.drawZoom = zoom
      this.drawSize = [width, height]
      if (this.canvas.width !== pixelWidth) this.canvas.width = pixelWidth
      if (this.canvas.height !== pixelHeight) this.canvas.height = pixelHeight
      this.canvas.style.width = `${width}px`
      this.canvas.style.height = `${height}px`
      L.DomUtil.setPosition(this.canvas, layerTopLeft)
      this.staticDirty = true
      this.prevTrajMeta = null
    }

    const scale = map.project([0, 1]).distanceTo(map.project([0, 0]))
    const project = (point: WorldPoint) => {
      const projected = map.latLngToContainerPoint([point.y, point.x])
      return { x: projected.x + padding, y: projected.y + padding }
    }

    if (this.staticDirty || this.baseCanvas.width !== pixelWidth || this.baseCanvas.height !== pixelHeight) {
      if (this.baseCanvas.width !== pixelWidth) this.baseCanvas.width = pixelWidth
      if (this.baseCanvas.height !== pixelHeight) this.baseCanvas.height = pixelHeight
      paintCoverage(
        this.baseCanvas,
        this.mask,
        this.tint,
        [...this.specs, ...this.persistentSpecs],
        this.geometry,
        project,
        scale,
        ratio,
        this.visible,
      )
      this.staticDirty = false
      this.prevTrajMeta = null
    }

    const outCtx = this.canvas.getContext('2d')
    if (!outCtx) return
    outCtx.setTransform(1, 0, 0, 1, 0, 0)
    outCtx.clearRect(0, 0, pixelWidth, pixelHeight)
    outCtx.drawImage(this.baseCanvas, 0, 0)

    if (this.trajectorySpecs.length === 1) {
      const spec = this.trajectorySpecs[0]
      const delta = this.buildIncrementalDelta(spec)
      if (delta !== null) {
        const skipBorder = !forceBorder
        paintCoverage(this.canvas, this.trajMask, this.tint, [delta], this.geometry, project, scale, ratio, this.visible, {
          preserveOutput: true,
          preserveMask: true,
          skipBorder,
        })
        if (skipBorder) this.scheduleBorderSettle()
        else this.clearBorderTimer()
      } else {
        this.clearBorderTimer()
        paintCoverage(
          this.canvas,
          this.trajMask,
          this.tint,
          this.trajectorySpecs,
          this.geometry,
          project,
          scale,
          ratio,
          this.visible,
          { preserveOutput: true, preserveMask: false, skipBorder: false },
        )
      }
      this.prevTrajMeta = snapshotTrajMeta(spec)
    } else if (this.trajectorySpecs.length > 1) {
      this.clearBorderTimer()
      this.prevTrajMeta = null
      paintCoverage(
        this.canvas,
        this.mask,
        this.tint,
        this.trajectorySpecs,
        this.geometry,
        project,
        scale,
        ratio,
        this.visible,
        { preserveOutput: true, preserveMask: false, skipBorder: false },
      )
    } else {
      this.clearBorderTimer()
      this.prevTrajMeta = null
    }
  }
}
