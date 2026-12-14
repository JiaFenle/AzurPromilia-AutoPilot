import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Select } from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { useRefreshChildEnvironment, useChildSessionRepair, useChildSessionSaveConfig, useChildSessionStatus } from '@/lib/queries'
import type { ChildSessionStatus } from '@/lib/types'
import { ChildSessionControls, ChildSessionMode, useChildSessionBusy } from '../patrol/ChildSessionBar'

const resolutions = [
  { value: '1280x720', label: '1280 × 720' },
  { value: '1600x900', label: '1600 × 900' },
  { value: '1920x1080', label: '1920 × 1080（默认）' },
]

const behaviorOptions = [
  ['auto_connect_on_start', '打开 APAP 时自动连接子会话'],
  ['auto_launch_game', '连接子会话后自动打开游戏'],
  ['suppress_startup_apps', '子会话登录时屏蔽开机自启软件'],
  ['logoff_on_exit', '关闭 APAP 时自动注销子会话'],
  ['gamepad_guard', '手柄输入穿透熔断（检测到手柄活动时自动暂停并弹出只读画面）'],
  ['hidden_error_guard', '隐藏画面异常停机保护（隐藏态异常停机时自动弹出只读画面并提醒）'],
] as const

const checks = [
  { key: 'is_windows_64bit', label: '64 位系统' },
  { key: 'is_system_supported', label: '系统版本与远程许可' },
  { key: 'is_child_sessions_enabled', label: '子会话开关（WTSEnableChildSessions）' },
  { key: 'is_term_service_running', label: '远程桌面服务（TermService）' },
  { key: 'is_schedule_service_running', label: '任务计划程序（Task Scheduler）' },
  { key: 'is_rdp_hardware_gpu_enabled', label: 'RDP 硬件 GPU 优先', warning: true },
] as const

const cardClass = 'space-y-3 rounded-xl border bg-card p-4'
const headingClass = 'text-sm font-semibold'

function BehaviorConfig({ status, disabled }: { status: ChildSessionStatus; disabled: boolean }) {
  const save = useChildSessionSaveConfig()
  const [pathDraft, setPathDraft] = useState<string | null>(null)
  const { config, detected_game_path: detectedPath } = status
  const resolution = [config.width, config.height].join('x')
  const options = resolutions.some(item => item.value === resolution) ? resolutions
    : [...resolutions, { value: resolution, label: resolution.replace('x', ' × ') + '（自定义）' }]
  const path = pathDraft ?? config.game_exe_path

  return (
    <section className={cardClass}>
      <h3 className={headingClass}>行为与路径配置</h3>
      <label htmlFor="child-session-game-path" className="block text-sm">游戏或启动器路径</label>
      <Input id="child-session-game-path" value={path} disabled={disabled}
        placeholder={detectedPath || 'E:\\AzurPromilia\\1.0.2.2\\launcher.exe'}
        onChange={(event) => setPathDraft(event.target.value)} />
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={disabled || !detectedPath || path === detectedPath}
          onClick={() => setPathDraft(detectedPath)}>
          填入自动检测路径
        </Button>
        <Button size="sm" disabled={disabled || path.trim() === config.game_exe_path}
          onClick={() => save.mutate({ game_exe_path: path.trim() }, { onSuccess: () => setPathDraft(null) })}>
          保存
        </Button>
      </div>
      <div className="divide-y rounded-lg border px-3">
        {behaviorOptions.map(([key, label]) => (
          <label key={key} className="flex items-center justify-between gap-3 py-2.5 text-sm">
            {label}
            <Switch checked={Boolean(config[key] ?? true)} disabled={disabled}
              onCheckedChange={(checked) => save.mutate({ [key]: checked })} />
          </label>
        ))}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm">子会话分辨率</span>
        <Select aria-label="子会话分辨率" className="w-52" value={resolution}
          options={options} disabled={disabled || save.isPending}
          onValueChange={(value) => {
            const [width, height] = value.split('x').map(Number)
            save.mutate({ width, height })
          }} />
      </div>
      <p className="text-xs text-muted-foreground">
        选择后自动保存，下次连接子会话时生效。缩放预览窗口不会改变分辨率。
      </p>
      {save.error && <p role="alert" className="text-xs text-destructive">{save.error.message}</p>}
    </section>
  )
}

export function ChildSessionPanel({ locked }: { locked: boolean }) {
  const query = useChildSessionStatus()
  const refresh = useRefreshChildEnvironment()
  const status = query.data
  const busy = useChildSessionBusy(status)
  const repair = useChildSessionRepair()
  const disabled = locked || busy || query.isError
  const env = status?.env
  const diagnostics = env?.diagnostics ?? []

  return (
    <section aria-labelledby="settings-child-session" className="space-y-4">
      <h2 id="settings-child-session" className="text-xl font-semibold tracking-tight">后台子会话</h2>
      <section className={cardClass}>
        <h3 className={headingClass}>运行模式</h3>
        <dl className="space-y-2 text-sm">
          <div>
            <dt className="font-medium">本机主桌面</dt>
            <dd className="text-muted-foreground">游戏与识别引擎均在当前桌面运行。</dd>
          </div>
          <div>
            <dt className="font-medium">后台子会话（单引擎隔离）</dt>
            <dd className="text-muted-foreground">主会话仅保留控制界面，不加载 OCR。子会话独占后端引擎与游戏，切屏保护可降低切换桌面时卡死的风险。注意：Windows 子会话仅隔离键鼠焦点，无法隔离物理/虚拟手柄输入，挂机期间请勿在主桌面使用手柄。</dd>
          </div>
        </dl>
        {status && <ChildSessionMode status={status} disabled={disabled} />}
        {query.isPending && <p role="status" className="text-xs text-muted-foreground">正在读取子会话状态…</p>}
        {query.isError && <p role="alert" className="text-xs text-warning">子会话接口不可用。{query.error.message}</p>}
      </section>

      <section className={cardClass}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className={headingClass}>系统环境体检</h3>
          {env?.os_display_name && <span className="text-xs text-muted-foreground">{env.os_display_name}</span>}
        </div>
        <ul className="grid gap-2 sm:grid-cols-2">
          {checks.map((check) => {
            const passed = env?.[check.key]
            const warning = 'warning' in check
            const tone = passed ? 'success' : passed === undefined || warning ? 'warning' : 'danger'
            const label = passed ? '通过' : passed === undefined ? '待检测' : warning ? '未启用' : '未通过'
            return (
              <li key={check.key} className="flex items-center justify-between gap-2 rounded-lg bg-muted/50 px-3 py-2 text-xs">
                {check.label}
                <Badge tone={tone} dot>{label}</Badge>
              </li>
            )
          })}
        </ul>
        {diagnostics.length > 0 && (
          <ul className="list-disc space-y-1 pl-5 text-xs text-warning">
            {diagnostics.map((diagnostic, index) => <li key={index}>{diagnostic}</li>)}
          </ul>
        )}
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={query.isFetching || refresh.isPending || busy}
            onClick={() => refresh.mutate()}>
            刷新检测
          </Button>
          <Button size="sm" disabled={disabled || !status?.host_available} onClick={() => repair.mutate()}>
            {repair.isPending ? '正在修复…' : '提权一键修复'}
          </Button>
        </div>
        {repair.error && <p role="alert" className="text-xs text-destructive">{repair.error.message}</p>}
      </section>

      {status && (
        <>
          <section className={cardClass}>
            <h3 className={headingClass}>子会话控制</h3>
            {status.mode === 'local' && <p className="text-xs text-muted-foreground">切换到后台子会话后即可启动。</p>}
            <ChildSessionControls status={status} locked={locked} busy={busy || query.isError} />
          </section>
          <BehaviorConfig status={status} disabled={disabled} />
          <details className={cardClass}>
            <summary className="cursor-pointer text-sm font-semibold">实时子会话日志（{status.logs.length}）</summary>
            {status.logs.length ? (
              <ul className="max-h-64 space-y-2 overflow-y-auto rounded-lg bg-muted/60 p-3 text-xs">
                {status.logs.map((log, index) => (
                  <li key={`${log.ts}-${index}`} className="break-words">
                    <span className="mr-2 font-mono text-muted-foreground">{log.ts} · {log.level}</span>
                    {log.message}
                  </li>
                ))}
              </ul>
            ) : <p className="text-xs text-muted-foreground">暂无子会话日志</p>}
          </details>
        </>
      )}
    </section>
  )
}
