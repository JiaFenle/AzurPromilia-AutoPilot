import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Play, Sparkles, Square } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Segmented } from '@/components/ui/segmented'
import { api, type MillStartPayload } from '@/lib/api'
import { cn } from '@/lib/utils'

const DEFAULT_PRODUCTS = [
  'product_wheat_flour',
  'product_moon_potato',
  'product_wolf_pepper',
  'product_tomato_sauce',
  'product_corn_flour',
  'product_pie_flour',
]

export function MillPanel() {
  const qc = useQueryClient()
  const [products, setProducts] = useState<string[]>(DEFAULT_PRODUCTS)
  const [preferHighQuality, setPreferHighQuality] = useState(false)
  const [loopEnabled, setLoopEnabled] = useState(false)
  const [loopIntervalSec, setLoopIntervalSec] = useState('0')
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [initialized, setInitialized] = useState(false)

  const statusQuery = useQuery({
    queryKey: ['mill-status'],
    queryFn: () => api.millStatus(),
    refetchInterval: (query) => (query.state.data?.running ? 1500 : 5000),
  })

  useEffect(() => {
    const cfg = statusQuery.data?.config
    if (!cfg || initialized) return
    if (Array.isArray(cfg.products) && cfg.products.length > 0) {
      setProducts(cfg.products)
    }
    setPreferHighQuality(Boolean(cfg.prefer_high_quality))
    setLoopEnabled(Boolean(cfg.loop_enabled))
    setLoopIntervalSec(String(cfg.loop_interval_sec ?? 0))
    setInitialized(true)
  }, [statusQuery.data?.config, initialized])

  const startMutation = useMutation({
    mutationFn: (payload: MillStartPayload) => api.millStart(payload),
    onSuccess: (res) => {
      setErrorMsg(null)
      qc.setQueryData(['mill-status'], res)
    },
    onError: (err) => {
      setErrorMsg(err instanceof Error ? err.message : '启动磨坊任务失败')
    },
  })

  const stopMutation = useMutation({
    mutationFn: () => api.millStop(),
    onSuccess: (res) => {
      setErrorMsg(null)
      qc.setQueryData(['mill-status'], res)
    },
    onError: (err) => {
      setErrorMsg(err instanceof Error ? err.message : '停止磨坊任务失败')
    },
  })

  const data = statusQuery.data
  const running = Boolean(data?.running)
  const availableProducts = data?.available_products ?? [
    { key: 'product_salt', label: '盐' },
    { key: 'product_wheat_flour', label: '金麦面粉' },
    { key: 'product_moon_potato', label: '新月薯泥' },
    { key: 'product_wolf_pepper', label: '狼椒粉' },
    { key: 'product_tomato_sauce', label: '红茄酱' },
    { key: 'product_corn_flour', label: '玉米粉' },
    { key: 'product_pie_flour', label: '派派粉' },
  ]

  const toggleProduct = (key: string) => {
    setProducts((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]))
  }

  const handleStart = () => {
    const interval = Number(loopIntervalSec)
    startMutation.mutate({
      products,
      prefer_high_quality: preferHighQuality,
      loop_enabled: loopEnabled,
      loop_interval_sec: Number.isFinite(interval) && interval > 0 ? interval : 0,
      skip_on_recipe_error: true,
    })
  }

  return (
    <div className="h-full overflow-y-auto bg-background p-6">
      <div className="mx-auto flex h-full min-h-[540px] max-w-6xl flex-col gap-5 lg:flex-row">
        {/* 左侧：磨坊上下式功能卡（沿用原右侧栏的紧凑上下布局） */}
        <section className="flex w-full shrink-0 flex-col rounded-2xl border border-border/70 bg-card p-5 shadow-xs lg:w-[400px]">
          <header className="mb-4 border-b border-border/60 pb-3">
            <h2 className="text-base font-semibold tracking-tight">磨坊生产</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              默认从大世界主界面自动进入，非循环完成后返回主界面
            </p>
          </header>

          <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto pr-0.5 text-sm">
            <div className="flex items-center justify-between rounded-xl border bg-muted/30 px-3 py-2.5">
              <div className="flex flex-col">
                <span className="text-xs text-muted-foreground">运行状态</span>
                <span className="font-medium">
                  {running ? `运行中 · 本次已排产 ${data?.started_count ?? 0} 格` : `待机 · 上次排产 ${data?.started_count ?? 0} 格`}
                </span>
              </div>
              {running ? (
                <Button
                  variant="destructive"
                  size="sm"
                  disabled={stopMutation.isPending}
                  onClick={() => stopMutation.mutate()}
                >
                  <Square className="mr-1.5 size-3.5" />
                  停止
                </Button>
              ) : (
                <Button
                  size="sm"
                  disabled={startMutation.isPending || products.length === 0}
                  onClick={handleStart}
                >
                  <Play className="mr-1.5 size-3.5" />
                  开始生产
                </Button>
              )}
            </div>

            {(errorMsg || data?.last_error) && (
              <div className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
                {errorMsg || data?.last_error}
              </div>
            )}

            <div className="space-y-2">
              <div className="text-xs font-medium text-muted-foreground">食材品质策略</div>
              <Segmented
                value={preferHighQuality ? 'high' : 'low'}
                onValueChange={(val: string) => setPreferHighQuality(val === 'high')}
                options={[
                  { value: 'low', label: '优先低品质' },
                  { value: 'high', label: '优先高品质' },
                ]}
              />
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between text-xs font-medium text-muted-foreground">
                <span>产物（已选 {products.length} 项）</span>
                <button
                  type="button"
                  className="text-primary hover:underline"
                  onClick={() => setProducts(DEFAULT_PRODUCTS)}
                  disabled={running}
                >
                  恢复默认
                </button>
              </div>
              <div className="grid grid-cols-2 gap-1.5">
                {availableProducts.map((item) => {
                  const checked = products.includes(item.key)
                  return (
                    <button
                      key={item.key}
                      type="button"
                      disabled={running}
                      onClick={() => toggleProduct(item.key)}
                      className={cn(
                        'flex items-center justify-between rounded-lg border px-2.5 py-1.5 text-left text-xs transition-colors',
                        checked
                          ? 'border-primary/50 bg-primary/10 font-medium text-foreground'
                          : 'border-border bg-background text-muted-foreground hover:bg-accent/50',
                        running && 'opacity-60',
                      )}
                    >
                      <span>{item.label}</span>
                      <span className="text-[10px]">{checked ? '已选' : '跳过'}</span>
                    </button>
                  )
                })}
              </div>
            </div>

            <div className="space-y-2 rounded-xl border p-3">
              <label className="flex cursor-pointer items-center justify-between text-xs">
                <span>循环执行</span>
                <input
                  type="checkbox"
                  checked={loopEnabled}
                  disabled={running}
                  onChange={(e) => setLoopEnabled(e.target.checked)}
                  className="size-4 accent-primary"
                />
              </label>
              {loopEnabled && (
                <div className="flex items-center justify-between gap-2 pt-1 text-xs">
                  <span className="text-muted-foreground">循环间隔(秒，0=自动监听)</span>
                  <Input
                    type="number"
                    min={0}
                    step={10}
                    disabled={running}
                    value={loopIntervalSec}
                    onChange={(e) => setLoopIntervalSec(e.target.value)}
                    className="h-7 w-24 text-right text-xs"
                  />
                </div>
              )}
            </div>

            <div className="flex min-h-[150px] flex-1 flex-col gap-1.5">
              <div className="text-xs font-medium text-muted-foreground">运行日志</div>
              <div className="min-h-0 flex-1 overflow-y-auto rounded-xl border bg-muted/20 p-2.5 font-mono text-[11px] leading-relaxed text-muted-foreground">
                {data?.logs && data.logs.length > 0 ? (
                  data.logs.map((line, idx) => (
                    <div key={idx} className="whitespace-pre-wrap break-all">
                      {line}
                    </div>
                  ))
                ) : (
                  <div>暂无日志。保持游戏在大世界主界面（或磨坊内），点击「开始生产」即可。</div>
                )}
              </div>
            </div>
          </div>
        </section>

        {/* 右侧留白虚线占位框 */}
        <section className="flex min-h-[240px] flex-1 flex-col items-center justify-center rounded-2xl border-2 border-dashed border-border/70 bg-muted/10 p-8 text-center">
          <div className="mb-3 grid size-11 place-items-center rounded-full bg-muted/60 text-muted-foreground">
            <Sparkles className="size-5" />
          </div>
          <p className="text-sm font-medium text-muted-foreground">更多实用工具许愿中</p>
        </section>
      </div>
    </div>
  )
}
