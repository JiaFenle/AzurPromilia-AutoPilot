import { ChevronDown, Cloud, LoaderCircle, Maximize2, Monitor } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Segmented } from '@/components/ui/segmented'
import { Tip } from '@/components/ui/tooltip'
import { api } from '@/lib/api'
import { watchPatrolResultScroll } from '@/lib/patrol-result-scroll'
import { isTaskActive, summarizeGates } from '@/lib/patrol-state'
import {
  useChildSessionConnect,
  useChildSessionDisconnect,
  useChildSessionClearAlert,
  useChildSessionLaunchGame,
  useChildSessionPending,
  useChildSessionPreview,
  useChildSessionRepair,
  useChildSessionSetMode,
  useChildSessionStatus,
  useGates,
  useHealth,
  useRecordedFollowPending,
} from '@/lib/queries'
import type { ChildSessionStatus } from '@/lib/types'
import { cn } from '@/lib/utils'
import { useEngine } from '@/stores/engine'
import { useUi } from '@/stores/ui'

const transitionLabels: Partial<Record<ChildSessionStatus['state'], string>> = {
  connecting: '正在连接子会话…',
  launching_worker: '正在子会话启动后端引擎…',
  disconnecting: '正在断开子会话…',
}

export function useChildSessionBusy(status?: ChildSessionStatus) {
  const pending = useChildSessionPending()
  return pending || !!(status && transitionLabels[status.state])
}

function CompactScrollingText({ text, className }: { text: string; className?: string }) {
  const ref = useRef<HTMLSpanElement>(null)
  const reducedMotion = useUi((s) => s.reducedMotion)
  useEffect(() => {
    const el = ref.current
    if (el) return watchPatrolResultScroll(el, reducedMotion)
  }, [text, reducedMotion])
  return (
    <Tip content={text} side="bottom">
      <span
        ref={ref}
        className={cn('patrol-result-scroll block min-w-0 max-w-full overflow-x-auto whitespace-nowrap', className)}
      >
        {text}
      </span>
    </Tip>
  )
}

export function ChildSessionMode({ status, disabled }: { status: ChildSessionStatus; disabled: boolean }) {
  const mode = useChildSessionSetMode()

  return (
    <div className="space-y-1.5">
      <Segmented
        aria-label="运行环境"
        value={status.mode}
        onValueChange={(value) => {
          if (value === 'local' || value === 'child') mode.mutate({ mode: value })
        }}
        options={[
          { value: 'local', label: '本机主桌面', disabled },
          { value: 'child', label: '后台子会话', disabled },
        ]}
      />
      {mode.error && <p role="alert" className="text-xs text-destructive">{mode.error.message}</p>}
    </div>
  )
}

/** 巡航面板顶部一行：运行环境切换 + 5/5 环境检查按钮及其明细。 */
export function RuntimeEnvControls() {
  const { data: status, isError } = useChildSessionStatus()
  const busy = useChildSessionBusy(status)
  const modeMutation = useChildSessionSetMode()
  const gates = useGates()
  const health = useHealth()
  const queryClient = useQueryClient()
  const snapshot = useEngine((s) => s.snapshot)
  const followPending = useRecordedFollowPending()

  const active = isTaskActive(snapshot) || snapshot.recording_active === true
  const locked = active || followPending
  const showGates = !active
  const demo = health.data?.simulate === true
  const cloudAvailable = health.data?.cloud_game_available === true
  const setCloudExpanded = useUi((s) => s.setCloudExpanded)
  const cloudStatus = useQuery({
    queryKey: ['cloud-game'],
    queryFn: api.cloudStatus,
    enabled: cloudAvailable,
    refetchInterval: (q) => (q.state.data?.active ? 1000 : false),
    refetchIntervalInBackground: true,
    retry: false,
  })
  const cloudCommand = useMutation({
    mutationFn: (action: 'open' | 'close') => api.cloudCommand(action),
    async onSuccess(data) {
      await queryClient.cancelQueries({ queryKey: ['cloud-game'] })
      queryClient.setQueryData(['cloud-game'], data)
      setCloudExpanded(data.active)
      void queryClient.invalidateQueries({ queryKey: ['gates'] })
    },
  })
  const [envBusyExtra, setEnvBusyExtra] = useState(false)
  const [envError, setEnvError] = useState('')
  const cloudActive = cloudAvailable && cloudStatus.data?.active === true
  const envBusy = busy || cloudCommand.isPending || envBusyExtra
  const currentEnv = cloudActive ? 'cloud' : (status?.mode === 'child' ? 'child' : 'local')

  const handleEnvChange = async (value: string) => {
    if (value === 'cloud') {
      setEnvError('当前版本还在调整，云游戏模式暂时无法使用。')
      return
    }
    setEnvError('')
    if (value === currentEnv || locked || envBusy) return
    setEnvBusyExtra(true)
    try {
      if (value === 'cloud') {
        if (status?.mode === 'child') {
          if (status.state !== 'disconnected' && status.state !== 'error') {
            await api.childSessionDisconnect({})
            await queryClient.invalidateQueries({ queryKey: ['child-session'] })
          }
          await modeMutation.mutateAsync({ mode: 'local' })
        }
        await cloudCommand.mutateAsync('open')
        return
      }
      if (value === 'local' || value === 'child') {
        if (cloudActive) {
          await cloudCommand.mutateAsync('close')
        }
        if (value === 'local' && status?.mode === 'child' && status.state !== 'disconnected' && status.state !== 'error') {
          await api.childSessionDisconnect({})
          await queryClient.invalidateQueries({ queryKey: ['child-session'] })
        }
        if (status && status.mode !== value) {
          await modeMutation.mutateAsync({ mode: value })
        }
      }
    } catch (err) {
      setEnvError(err instanceof Error ? err.message : '切换运行环境失败')
    } finally {
      setEnvBusyExtra(false)
    }
  }
  const rows = gates.data?.rows ?? []
  const gateState = summarizeGates(gates.data?.rows, gates.isPending, gates.error)
  const passed = gateState.status === 'passed'
  const okCount = rows.filter((r) => r.ok).length
  const totalCount = rows.length
  const [choice, setChoice] = useState<{ key: string; open: boolean } | null>(null)
  const [borderlessBusy, setBorderlessBusy] = useState(false)
  const [borderlessMsg, setBorderlessMsg] = useState('')
  const gateKey = `${gateState.status}:${gateState.detail}`
  // 全通过默认收起；有异常自动展开
  const expanded = showGates && (choice?.key === gateKey ? choice.open : !passed && gateState.status !== 'loading')
  const gameConnected = rows.some((r) => r.name === '游戏窗口已连接' && r.ok)
  const hasChildBar = Boolean(status && !isError)

  const handleBorderless = async () => {
    setBorderlessBusy(true)
    setBorderlessMsg('')
    try {
      const res = await api.toggleGameBorderless()
      setBorderlessMsg(res.ok ? (res.message || '已切换窗口模式') : (res.error || '切换失败'))
      await queryClient.invalidateQueries({ queryKey: ['gates'] })
    } catch (err) {
      setBorderlessMsg(err instanceof Error ? err.message : '切换失败')
    } finally {
      setBorderlessBusy(false)
    }
  }

  const gateTip = demo && passed ? '演示环境就绪（点击展开检查项）' : `${gateState.title}${gateState.detail ? ` · ${gateState.detail}` : ''}`

  return (
    <section
      aria-label="运行环境与巡航前检查"
      className={cn(
        'mb-3 shrink-0 overflow-hidden rounded-xl border bg-muted/20 transition-colors',
        showGates && !passed && gateState.status !== 'loading' ? 'border-warning/45 bg-warning/[0.03]' : 'border-border/70',
      )}
    >
      <div className="flex items-center gap-2 p-1.5">
        {(hasChildBar && status) || cloudAvailable ? (
          <Segmented
            compact
            aria-label="运行环境"
            className="min-w-0 flex-1 [&_button]:whitespace-nowrap [&_button]:text-[11px]"
            value={currentEnv}
            onValueChange={(value) => {
              void handleEnvChange(value)
            }}
            onSameValueClick={(value) => {
              if (value !== 'cloud') setEnvError('')
            }}
            options={[
              { value: 'local', label: '主桌面', disabled: locked || envBusy },
              ...(hasChildBar ? [{ value: 'child', label: '子会话后台', disabled: locked || envBusy }] : []),
              ...(cloudAvailable ? [{ value: 'cloud', label: <span title="当前版本还在调整，暂时无法使用" className="text-muted-foreground/45 opacity-55">云游戏</span>, disabled: locked || envBusy }] : []),
            ]}
          />
        ) : (
          <span className="px-2 text-[11px] font-medium text-muted-foreground">主桌面</span>
        )}
        {showGates && (
          <Tip content={gateTip} side="left">
            <button
              type="button"
              aria-expanded={expanded}
              aria-label="展开或收起环境检查详情"
              onClick={() => setChoice({ key: gateKey, open: !expanded })}
              className={cn(
                'inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg border px-2 text-[11px] font-medium transition-colors',
                passed
                  ? 'border-emerald-500/25 bg-emerald-500/10 text-emerald-700 hover:bg-emerald-500/15 dark:text-emerald-400'
                  : gateState.status === 'loading'
                    ? 'border-border/60 bg-background text-muted-foreground hover:bg-muted/60'
                    : 'border-warning/40 bg-warning/15 text-warning hover:bg-warning/20',
                expanded && 'ring-1 ring-border',
              )}
            >
              {gateState.status === 'loading' ? (
                <LoaderCircle className="size-3 animate-spin" />
              ) : (
                <span className={cn('size-1.5 rounded-full', passed ? 'bg-emerald-500' : 'bg-warning')} />
              )}
              <span className="whitespace-nowrap tabular-nums">
                {totalCount > 0 ? `${okCount}/${totalCount}` : (passed ? '就绪' : '检查中')}
              </span>
              <ChevronDown className={cn('size-3 opacity-70 transition-transform', expanded && 'rotate-180')} />
            </button>
          </Tip>
        )}
      </div>

      {/* 模式切换报错行始终保留 */}
      {(envError || modeMutation.error || cloudCommand.error) && (
        <p role="alert" className="break-words border-t border-destructive/20 bg-destructive/5 px-3 py-1.5 text-[11px] text-destructive">
          {envError || cloudCommand.error?.message || modeMutation.error?.message}
        </p>
      )}

      {/* 5 项环境明细抽屉：全通过默认收起、有异常自动展开 */}
      {expanded && (
        <div
          className={cn(
            'flex max-h-52 flex-col overflow-y-auto border-t px-2 py-1.5',
            passed ? 'border-border/60 bg-muted/25' : 'border-warning/25 bg-warning/[0.04]',
          )}
        >
          {gateState.status !== 'passed' && gateState.status !== 'failed' && (
            <p role={gateState.status === 'error' ? 'alert' : 'status'} className="px-1 py-1 text-[11px] text-warning">
              {gateState.detail}。检查会自动重试。
            </p>
          )}
          {rows.map((g) => (
            <div key={g.name} className="flex min-w-0 items-center gap-1.5 px-1 py-1 text-[11px]">
              <span className={cn('size-1.5 shrink-0 rounded-full', g.ok ? 'bg-primary' : 'bg-destructive')} />
              <span className="shrink-0 text-foreground">{g.name}</span>
              <CompactScrollingText
                text={g.text}
                className={cn('ml-auto flex-1 text-right text-[10px]', g.ok ? 'text-muted-foreground' : 'text-destructive')}
              />
            </div>
          ))}
          {!demo && gameConnected && (
            <div className="mt-1 flex flex-col gap-1.5 border-t border-border/50 px-1 pt-1.5 pb-0.5">
              <span className="break-words text-[10px] text-muted-foreground">
                {borderlessMsg || '1080p 屏窗口化被遮挡时可一键去边框'}
              </span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-6 w-full gap-1 px-2 text-[11px]"
                disabled={borderlessBusy}
                onClick={() => void handleBorderless()}
              >
                <Maximize2 className="size-3" />
                {borderlessBusy ? '切换中…' : '伪无边框 / 窗口化'}
              </Button>
            </div>
          )}
        </div>
      )}
    </section>
  )
}

export function ChildSessionControls({
  status,
  locked,
  busy,
}: {
  status: ChildSessionStatus
  locked: boolean
  busy: boolean
}) {
  const connect = useChildSessionConnect()
  const disconnect = useChildSessionDisconnect()
  const preview = useChildSessionPreview()
  const launchGame = useChildSessionLaunchGame()
  const clearAlert = useChildSessionClearAlert()
  const [error, setError] = useState('')
  const callbacks = {
    onSuccess: () => setError(''),
    onError: (failure: Error) => setError(failure.message),
  }
  const transition = transitionLabels[status.state]
  const canConnect = status.state === 'disconnected' || status.state === 'error'
  const gamePath = status.config.game_exe_path.trim() || status.detected_game_path
  const disabled = busy || status.mode !== 'child'

  return (
    <div className="space-y-2">
      {!status.host_available && (
        <p className="break-words text-xs text-warning">缺少原生子会话宿主 native/apap_child_session_host.exe</p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {transition && <Badge role="status" tone="warning" dot="pulse">{transition}</Badge>}
        {canConnect && (
          <>
            <span role="status" className={status.state === 'error' ? 'text-xs text-destructive' : 'text-xs text-muted-foreground'}>
              {status.state === 'error' ? status.last_error || '子会话启动失败' : '子会话未启动'}
            </span>
            <Button size="sm" disabled={disabled || locked || !status.host_available || status.env?.is_ready === false}
              onClick={() => connect.mutate({}, callbacks)}>
              启动子会话
            </Button>
          </>
        )}
        {status.state === 'ready' && (
          <>
            <Badge role="status" tone="success" dot>
              子会话{status.session_id != null && ` #${status.session_id}`} 就绪（{status.config.width}×{status.config.height}）
            </Badge>
            {status.preview_visible ? (
              <>
                <Button size="sm" variant="outline" disabled={disabled}
                  onClick={() => preview.mutate({ visible: false }, callbacks)}>
                  隐藏画面
                </Button>
                <Tip content={status.preview_read_only ? '当前为只读模式（已锁定键鼠，点击切换为可操作）' : '当前为可操作模式（点击锁定键鼠防误触）'}>
                  <Button size="sm" variant="outline" disabled={disabled}
                    onClick={() => preview.mutate({ visible: true, read_only: !status.preview_read_only }, callbacks)}>
                    {status.preview_read_only ? '允许操作' : '切回只读'}
                  </Button>
                </Tip>
              </>
            ) : (
              <>
                <Tip content="仅显示画面用于观看，锁定鼠标和键盘防止误点游戏">
                  <Button size="sm" variant="outline" disabled={disabled}
                    onClick={() => preview.mutate({ visible: true, read_only: true }, callbacks)}>
                    只读画面
                  </Button>
                </Tip>
                <Tip content="显示画面并允许用鼠标和键盘操作子会话">
                  <Button size="sm" variant="outline" disabled={disabled}
                    onClick={() => preview.mutate({ visible: true, read_only: false }, callbacks)}>
                    操作画面
                  </Button>
                </Tip>
              </>
            )}
            <Tip content={gamePath ? <span className="break-all">{gamePath}</span> : '请先配置游戏或启动器路径'}>
              <span className="inline-flex" tabIndex={!gamePath ? 0 : undefined}>
                <Button size="sm" variant="outline" disabled={disabled || !gamePath}
                  onClick={() => launchGame.mutate({}, callbacks)}>
                  开游戏
                </Button>
              </span>
            </Tip>
            <Button size="sm" variant="ghost" disabled={disabled || locked} onClick={() => disconnect.mutate({}, callbacks)}>
              断开
            </Button>
          </>
        )}
      </div>
      {status.safety_alert && (
        <div role="alert" className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-2.5 py-2 text-xs text-destructive">
          <div className="space-y-0.5">
            <p className="font-semibold">{status.safety_alert.title}（{status.safety_alert.ts}）</p>
            <p>{status.safety_alert.message}</p>
          </div>
          <Button size="sm" variant="outline" disabled={clearAlert.isPending} onClick={() => clearAlert.mutate(undefined)}>
            已知悉
          </Button>
        </div>
      )}
      {status.mode === 'child' && status.gamepad_connected && (
        <p role="status" className="text-xs text-warning">
          检测到本机已连接手柄（{status.gamepad_count ?? 1} 个）：子会话仅隔离键鼠，无法隔离手柄输入，挂机期间切勿在主桌面使用手柄。
        </p>
      )}
      {canConnect && status.mode === 'child' && !status.gamepad_connected && (
        <p className="text-xs text-muted-foreground">
          提示：后台子会话仅隔离键鼠，无法隔离手柄输入；挂机期间请勿在主桌面使用手柄。
        </p>
      )}
      {canConnect && status.mode === 'child' && status.game_in_main_session && (
        <p className="text-xs text-warning">检测到主桌面正在运行游戏，建议先关闭后再在子会话启动</p>
      )}
      {error && error !== status.last_error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </div>
  )
}

/** 巡航页内保留的后台子会话 / 内嵌云游戏控制；运行环境切换与 5/5 检查在面板顶部由 RuntimeEnvControls 负责。 */
export function ChildSessionBar({ locked }: { locked: boolean }) {
  const { data: status, isError } = useChildSessionStatus()
  const busy = useChildSessionBusy(status)
  const repair = useChildSessionRepair()
  const health = useHealth()
  const queryClient = useQueryClient()
  const cloudAvailable = health.data?.cloud_game_available === true
  const cloudExpanded = useUi((s) => s.cloudExpanded)
  const setCloudExpanded = useUi((s) => s.setCloudExpanded)
  const cloudStatus = useQuery({
    queryKey: ['cloud-game'],
    queryFn: api.cloudStatus,
    enabled: cloudAvailable,
    refetchInterval: (q) => (q.state.data?.active ? 1000 : false),
    refetchIntervalInBackground: true,
    retry: false,
  })
  const cloudCommand = useMutation({
    mutationFn: (action: 'open' | 'close') => api.cloudCommand(action),
    async onSuccess(data) {
      await queryClient.cancelQueries({ queryKey: ['cloud-game'] })
      queryClient.setQueryData(['cloud-game'], data)
      setCloudExpanded(data.active)
      void queryClient.invalidateQueries({ queryKey: ['gates'] })
    },
  })
  const cloud = cloudStatus.data

  if (cloudAvailable && cloud?.active) {
    return (
      <section aria-label="内嵌云游戏" className="mb-3 overflow-hidden rounded-xl border border-border bg-card">
        <div className="flex flex-wrap items-center gap-2 px-3 py-2">
          <Badge role="status" tone={cloud.ready ? 'success' : 'warning'} dot={cloud.ready ? true : 'pulse'}>
            <Cloud className="mr-1 size-3" />
            {cloud.ready ? `云游戏就绪（${cloud.width}×${cloud.height}）` : cloud.message}
          </Badge>
          <Button
            size="sm"
            variant="outline"
            disabled={cloudCommand.isPending}
            onClick={() => setCloudExpanded(!cloudExpanded)}
          >
            {cloudExpanded ? '收起画面' : '展开画面'}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={locked || cloudCommand.isPending}
            title={locked ? '请先停止任务' : '断开网页并切回本机主桌面'}
            onClick={() => cloudCommand.mutate('close')}
          >
            <Monitor className="mr-1 size-3.5" />
            断开切回主桌面
          </Button>
        </div>
        {cloudCommand.error && (
          <p role="alert" className="border-t border-destructive/20 bg-destructive/5 px-3 py-1.5 text-xs text-destructive">
            {cloudCommand.error.message}
          </p>
        )}
      </section>
    )
  }

  if (isError || !status || status.mode !== 'child') return null

  return (
    <section aria-label="后台子会话" className="mb-3 overflow-hidden rounded-xl border border-border bg-card">
      <div className="space-y-2 px-3 py-2">
        {status.env && !status.env.is_ready && (
          <div className="flex flex-wrap items-center gap-2 text-xs text-warning">
            <span>子会话系统环境未就绪</span>
            <Button size="sm" variant="outline" disabled={locked || busy || !status.host_available}
              onClick={() => repair.mutate()}>
              一键修复
            </Button>
          </div>
        )}
        {repair.error && <p role="alert" className="text-xs text-destructive">{repair.error.message}</p>}
        <ChildSessionControls status={status} locked={locked} busy={busy} />
      </div>
    </section>
  )
}