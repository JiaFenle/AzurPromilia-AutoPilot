import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Cloud, Monitor } from 'lucide-react'
import { api } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { useEngine } from '@/stores/engine'
import { useUi } from '@/stores/ui'
import { cn } from '@/lib/utils'

const queryKey = ['cloud-game']

export function CloudGame() {
  const client = useQueryClient()
  const expanded = useUi((s) => s.cloudExpanded)
  const setExpanded = useUi((s) => s.setCloudExpanded)
  const [layoutError, setLayoutError] = useState(false)
  const surface = useRef<HTMLDivElement>(null)
  const layouts = useRef(Promise.resolve())
  const busy = useEngine(({ snapshot: s }) => s.running || s.enabled || s.paused || s.preparing)
  const status = useQuery({
    queryKey,
    queryFn: api.cloudStatus,
    refetchInterval: (q) => q.state.data?.active ? 1000 : false,
    refetchIntervalInBackground: true,
    retry: false,
  })
  const wasBusyRef = useRef(false)
  const command = useMutation({
    mutationFn: (action: 'open' | 'close') => api.cloudCommand(action),
    async onSuccess(data) {
      await client.cancelQueries({ queryKey })
      client.setQueryData(queryKey, data)
      setExpanded(data.active)
    },
  })
  const game = status.data
  const visible = expanded && !!game?.active

  useEffect(() => {
    const isBusy = Boolean(busy)
    if (isBusy && !wasBusyRef.current && expanded) {
      setExpanded(false)
    }
    wasBusyRef.current = isBusy
  }, [busy, expanded, setExpanded])

  useEffect(() => {
    void client.invalidateQueries({ queryKey: ['gates'] })
  }, [client, game?.state])

  useEffect(() => {
    const element = surface.current
    if (!visible || !element) return
    // Serialize moves so a late resize cannot put the native child above the map.
    function layout(bounds: number[] | null, radius = 0) {
      layouts.current = layouts.current.then(async () => {
        try {
          await api.cloudCommand('layout', bounds, radius)
          setLayoutError(false)
        } catch {
          setLayoutError(true)
        }
      })
    }
    const sync = () => {
      const r = element.getBoundingClientRect()
      if (!r.width || !r.height) return
      // WebView2 is a native sibling. Send the actual CSS clip, including the theme radius.
      const radius = parseFloat(getComputedStyle(element).borderTopLeftRadius) || 0
      layout([r.left / innerWidth, r.top / innerHeight, r.width / innerWidth, r.height / innerHeight], radius / innerWidth)
    }
    const observer = new ResizeObserver(sync)
    observer.observe(element)
    window.addEventListener('resize', sync)
    return () => {
      observer.disconnect()
      window.removeEventListener('resize', sync)
      layout(null)
    }
  }, [visible])

  const error = command.error?.message || status.error?.message || (layoutError && '显示区域同步失败，请重新展开')
  return (
    <>
      {game?.active && (
        <button
          className="mr-2 flex h-6 items-center gap-2 rounded-lg px-3 hover:bg-background disabled:opacity-50"
          disabled={command.isPending || status.isPending}
          aria-expanded={visible}
          title="展开或收起云游戏，保持串流连接"
          onClick={() => setExpanded(!expanded)}
        >
          <Cloud className="size-4" />
          <span role={game.state === 'login' ? 'alert' : 'status'} className={cn('flex items-center gap-2', !game.ready && 'text-warning')}>
            <span className={cn('size-1.5 rounded-full', game.ready ? 'bg-primary' : 'bg-warning')} />
            {game.message}
          </span>
        </button>
      )}
      {error && <span role="alert" className="mr-2 text-destructive">{error}</span>}
      {visible && game && (
        <section aria-label="云游戏" className="fixed inset-x-2 bottom-2 top-8 z-[900] flex flex-col rounded-2xl border bg-background shadow-xl">
          <div className="flex shrink-0 items-center gap-4 px-5 py-3">
            <Button variant="outline" size="sm" onClick={() => setExpanded(false)}>
              <ArrowLeft /> 返回工作台
            </Button>
            <div className="flex-1">
              <h2 className="text-sm font-semibold">云·蓝色星原</h2>
              <p className="text-muted-foreground">
                {busy
                  ? '脚本运行中，请勿点击或移动鼠标以免干扰自动操作'
                  : (game.ready ? `${game.width} × ${game.height} · 进入游戏世界后，返回工作台开始巡航或开启常驻扫描` : game.message)}
              </p>
            </div>
            <Button
              variant="ghost" size="sm" disabled={busy || command.isPending}
              title={busy ? '请先停止任务' : '断开网页并切回本机游戏窗口'}
              onClick={() => command.mutate('close')}
            >
              <Monitor /> 关闭云游戏并切回 Windows
            </Button>
          </div>
          <div ref={surface} className="mx-4 grid min-h-0 flex-1 place-items-center overflow-hidden rounded-lg bg-black text-white/75">
            {game.state === 'failed' ? game.message : '正在打开官方云游戏网页…'}
          </div>
          <p className="px-5 py-3 text-muted-foreground">
            在官网内手动登录。返回工作台后串流保持连接，可能继续消耗云游戏时长。结束时请先在网页内退出游戏。
          </p>
        </section>
      )}
    </>
  )
}
