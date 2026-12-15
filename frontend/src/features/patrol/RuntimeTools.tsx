import { useQueryClient } from '@tanstack/react-query'
import { hasDialog } from '@/lib/dialogs'
import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Download, Pause, Play, ScrollText, Settings, Square, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Tip } from '@/components/ui/tooltip'
import { api } from '@/lib/api'
import { useEngineCommand, useHealth, useLogs, useOpenOutput } from '@/lib/queries'
import { displayRuntimeInfo, isTaskActive, runtimePresentation } from '@/lib/patrol-state'
import { cn, formatElapsed } from '@/lib/utils'
import { useEngine } from '@/stores/engine'
import { useUi } from '@/stores/ui'

/** 全局操作与非模态诊断抽屉；不会因为切页或停止任务丢失最近运行快照。 */
export function RuntimeTools({ mini = false }: { mini?: boolean }) {
  const [open, setOpen] = useState(false)
  const [onlyErrors, setOnlyErrors] = useState(false)
  const [copied, setCopied] = useState(false)
  const [exportingDiag, setExportingDiag] = useState(false)
  const [message, setMessage] = useState('')
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const navLeft = (triggerRef.current ? getComputedStyle(triggerRef.current).getPropertyValue('--nav-w').trim() : '') || '220px'
  const { snapshot, lastRun, connected, bootError } = useEngine()
  const simulate = useHealth().data?.simulate
  const mode = runtimePresentation(simulate)
  const active = isTaskActive(snapshot)
  const command = useEngineCommand()
  const mutate = command.mutate
  const logs = useLogs(open || connected, open ? 2_000 : 6_000)
  const diag = logs.data?.diagnostics
  const errLines = logs.data?.error_lines ?? []
  const alertTotal = (diag?.error_count ?? 0) + (diag?.warn_count ?? 0)
  const hasError = (diag?.error_count ?? 0) > 0 || errLines.some((l) => l.includes('[ERROR]') || l.includes('安全停止'))
  const badgeCount = alertTotal > 0 ? alertTotal : errLines.length
  const output = useOpenOutput()
  const info = displayRuntimeInfo((active ? snapshot : lastRun)?.info ?? snapshot.info, simulate)
  const qc = useQueryClient()
  const { page, setPage } = useUi()
  const start = useCallback(() => mutate('start', { onError: () => setOpen(true) }), [mutate])
  const pause = useCallback(() => mutate('pause', { onError: () => setOpen(true) }), [mutate])
  const resume = useCallback(() => mutate('resume', { onError: () => setOpen(true) }), [mutate])
  const stop = useCallback(
    () =>
      mutate('stop', {
        onError: () => setOpen(true),
        onSettled: () => {
          void qc.invalidateQueries({ queryKey: ['mill-status'] })
        },
      }),
    [mutate, qc],
  )
  const copySummary = useCallback(async () => {
    const text = diag?.summary_text || errLines.slice(-25).join('\n') || logs.data?.text?.slice(-3000) || ''
    if (!text) return
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      setMessage('复制失败，请手动选中下方文本复制。')
    }
  }, [diag?.summary_text, errLines, logs.data?.text])
  const exportDiag = useCallback(async () => {
    if (exportingDiag) return
    setExportingDiag(true)
    setMessage('')
    try {
      const res = await api.exportDiagnostics({ run_id: null, open_folder: true })
      const sizeMb = (res.size_bytes / (1024 * 1024)).toFixed(2)
      if (!res.opened_folder) {
        const blob = await api.downloadExportBlob(res.filename)
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = res.filename
        a.click()
        window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      }
      setMessage(
        `已导出运行日志包 ${res.filename}（${sizeMb} MiB，共 ${res.file_count} 个文件${res.truncated ? '，超出体积上限部分已跳过' : ''}）${res.opened_folder ? '，已在文件夹中选中。' : '。'}`,
      )
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '导出运行日志包失败。')
    } finally {
      setExportingDiag(false)
    }
  }, [exportingDiag])
  useEffect(() => {
    const handle = (event: KeyboardEvent) => {
      if (event.defaultPrevented || hasDialog()) return
      if (event.repeat || event.isComposing) return
      if (event.key === 'Escape' && (active || !connected)) {
        event.preventDefault()
        stop()
      }
      if (event.ctrlKey && /^[1-5]$/.test(event.key)) {
        event.preventDefault()
        useUi
          .getState()
          .setPage(
            (['patrol', 'discoveries', 'routes', 'history', 'settings'] as const)[Number(event.key) - 1],
          )
      }
    }
    window.addEventListener('keydown', handle)
    return () => window.removeEventListener('keydown', handle)
  }, [active, connected, stop])
  const running = snapshot.running === true
  const paused = snapshot.paused === true
  const settingsActive = page === 'settings'

  return (
    <>
      <div
        className={cn(
          'flex w-full items-center',
          mini
            ? 'flex-col gap-1.5'
            : 'gap-1 rounded-xl border border-border/60 bg-card/80 p-1 shadow-2xs',
        )}
      >
        {/* 主控制区：启动 / 暂停 / 继续 +（运行或异常时）停止 */}
        {!connected ? (
          <Tip content="后端未连接；点击尝试停止" side="right">
            <Button
              size={mini ? 'icon-sm' : 'sm'}
              variant="ghost"
              aria-label="全局停止"
              className={cn(
                'text-destructive hover:bg-destructive/10 hover:text-destructive',
                !mini && 'h-8 flex-1 justify-center gap-1.5 rounded-lg px-2 text-xs font-medium',
              )}
              disabled={command.isPending}
              onClick={stop}
            >
              <Square className="size-3.5" />
              {!mini && <span>未连接</span>}
            </Button>
          </Tip>
        ) : running ? (
          <>
            <Tip content="暂停任务" side="right">
              <Button
                size={mini ? 'icon-sm' : 'sm'}
                variant="ghost"
                aria-label="暂停任务"
                className={cn(
                  'text-amber-600 hover:bg-amber-500/10 hover:text-amber-600 dark:text-amber-400',
                  !mini && 'h-8 flex-1 justify-center gap-1.5 rounded-lg px-2 text-xs font-medium',
                )}
                disabled={command.isPending}
                onClick={pause}
              >
                <Pause className="size-3.5" />
                {!mini && <span>暂停</span>}
              </Button>
            </Tip>
            <Tip content="停止任务（Esc）" side="right">
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label="全局停止"
                className="h-8 w-8 shrink-0 rounded-lg text-destructive hover:bg-destructive/10 hover:text-destructive"
                disabled={command.isPending}
                onClick={stop}
              >
                <Square className="size-3.5" />
              </Button>
            </Tip>
          </>
        ) : paused ? (
          <>
            <Tip content="继续运行" side="right">
              <Button
                size={mini ? 'icon-sm' : 'sm'}
                variant="ghost"
                aria-label="继续运行"
                className={cn(
                  'text-primary hover:bg-primary/10 hover:text-primary',
                  !mini && 'h-8 flex-1 justify-center gap-1.5 rounded-lg px-2 text-xs font-medium',
                )}
                disabled={command.isPending}
                onClick={resume}
              >
                <Play className="size-3.5" />
                {!mini && <span>继续</span>}
              </Button>
            </Tip>
            <Tip content="停止任务（Esc）" side="right">
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label="全局停止"
                className="h-8 w-8 shrink-0 rounded-lg text-destructive hover:bg-destructive/10 hover:text-destructive"
                disabled={command.isPending}
                onClick={stop}
              >
                <Square className="size-3.5" />
              </Button>
            </Tip>
          </>
        ) : active ? (
          <Tip content="停止任务（Esc），通过受保护的后端命令执行" side="right">
            <Button
              size={mini ? 'icon-sm' : 'sm'}
              variant="ghost"
              aria-label="全局停止"
              className={cn(
                'text-destructive hover:bg-destructive/10 hover:text-destructive',
                !mini && 'h-8 flex-1 justify-center gap-1.5 rounded-lg px-2 text-xs font-medium',
              )}
              disabled={command.isPending}
              onClick={stop}
            >
              <Square className="size-3.5" />
              {!mini && <span>停止</span>}
            </Button>
          </Tip>
        ) : (
          <Tip content={snapshot.recording_active ? '录制中，请先结束录制' : '快速开始任务'} side="right">
            <Button
              size={mini ? 'icon-sm' : 'sm'}
              variant="ghost"
              aria-label="快速开始"
              className={cn(
                'text-primary hover:bg-primary/10 hover:text-primary',
                !mini && 'h-8 flex-1 justify-center gap-1.5 rounded-lg px-2 text-xs font-medium',
              )}
              disabled={command.isPending || snapshot.recording_active === true}
              onClick={start}
            >
              <Play className="size-3.5" />
              {!mini && <span>启动</span>}
            </Button>
          </Tip>
        )}

        {!mini && <div className="h-4 w-px shrink-0 bg-border/70" />}

        {/* 日志按钮 */}
        <Tip content={badgeCount > 0 ? `运行日志与诊断（检测到 ${badgeCount} 条异常/警告）` : '运行日志与诊断'} side="right">
          <Button
            ref={triggerRef}
            size="icon-sm"
            variant="ghost"
            aria-label="运行日志与诊断"
            className={cn('relative h-8 w-8 shrink-0 rounded-lg', open ? 'bg-accent text-foreground' : 'text-muted-foreground hover:text-foreground')}
            onClick={() => setOpen(!open)}
          >
            <ScrollText className="size-4" />
            {badgeCount > 0 && (
              <span
                className={`absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] font-bold text-white ${
                  hasError ? 'bg-destructive' : 'bg-amber-500'
                }`}
              >
                {badgeCount > 99 ? '99+' : badgeCount}
              </span>
            )}
          </Button>
        </Tip>

        {/* 设置齿轮按钮 */}
        <Tip content="设置" side="right">
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label="设置"
            aria-current={settingsActive ? 'page' : undefined}
            className={cn(
              'h-8 w-8 shrink-0 rounded-lg',
              settingsActive
                ? 'bg-accent text-primary'
                : 'text-muted-foreground hover:text-foreground',
            )}
            onClick={() => void setPage('settings')}
          >
            <Settings className="size-4" />
          </Button>
        </Tip>
      </div>
      {open &&
        createPortal(
          <section
            role="dialog"
            aria-modal="false"
            aria-label="运行日志与诊断"
            style={{ left: navLeft }}
            className="fixed right-2 bottom-2 z-[2000] max-h-[50vh] overflow-y-auto rounded-2xl border bg-card p-4 shadow-2xl"
          >
          <header className="flex items-center gap-3">
            <h2 className="flex-1 text-sm font-semibold">运行日志与诊断</h2>
            <span className="text-xs text-muted-foreground">{connected ? snapshot.phase : '状态连接已断开'}</span>
            <Button size="sm" variant="outline" disabled={command.isPending} onClick={stop}>
              停止任务
            </Button>
            <Button size="icon-sm" variant="ghost" aria-label="收起运行诊断" onClick={() => setOpen(false)}>
              <X />
            </Button>
          </header>
          {(command.error || bootError || snapshot.boot_error) && (
            <p role="alert" className="mt-2 text-xs text-destructive">
              {command.error?.message || snapshot.boot_error || bootError}
            </p>
          )}
          <div className="mt-3 grid grid-cols-2 gap-5">
            <div className="text-xs">
              <p className="font-medium">
                {mode.kind === 'real' ? (active ? '当前运行信息' : '最近活动快照（停止后保留）') : mode.title} ·{' '}
                {formatElapsed((active ? snapshot : lastRun)?.elapsed ?? 0)}
              </p>
              {!Object.keys(info).length && <p className="mt-2 text-muted-foreground">尚无运行快照。</p>}
              <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
                {Object.entries(info).map(([key, value]) => (
                  <div key={key} className="contents">
                    <dt className="text-muted-foreground">{key}</dt>
                    <dd className="break-all font-mono">{String(value ?? '—')}</dd>
                  </div>
                ))}
              </dl>
              <Button
                size="sm"
                variant="outline"
                className="mt-3"
                disabled={output.isPending}
                onClick={async () => {
                  try {
                    const result = await output.mutateAsync()
                    setMessage(result.readonly ? '演示模式：未打开本机目录。' : '已打开输出目录。')
                  } catch {
                    /* mutation错误在抽屉显示。 */
                  }
                }}
              >
                打开输出目录
              </Button>
              {(output.error || message) && (
                <p role={output.error ? 'alert' : 'status'} className="mt-2 text-xs text-muted-foreground">
                  {output.error?.message ?? message}
                </p>
              )}
              <Button
                size="sm"
                variant="ghost"
                className="mt-2"
                onClick={async () => {
                  await useUi.getState().setPage('settings')
                  if (useUi.getState().page === 'settings') {
                    useUi.getState().setSettingsSection('about')
                    setOpen(false)
                  }
                }}
              >
                关于与诊断
              </Button>
              <p className="mt-3 text-[11px] text-muted-foreground">
                Ctrl+1～5切换页面；Esc停止。真实引擎需要发行包的管理员入口，本页面不会自动提权。
              </p>
            </div>
            <div className="text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="font-medium">
                  运行日志与告警
                  {logs.data?.log_file && (
                    <span className="ml-1.5 font-mono text-[10px] text-muted-foreground">{logs.data.log_file}</span>
                  )}
                </h3>
                <div className="flex items-center gap-1">
                  <Button
                    size="sm"
                    variant={onlyErrors ? 'default' : 'outline'}
                    className="h-6 px-2 text-[11px]"
                    onClick={() => setOnlyErrors(!onlyErrors)}
                  >
                    仅异常/警告 ({errLines.length})
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-6 px-2 text-[11px]"
                    onClick={() => void copySummary()}
                  >
                    {copied ? '已复制摘要' : '一键复制诊断'}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-6 gap-1 px-2 text-[11px]"
                    disabled={exportingDiag}
                    title="导出包含环境信息、程序日志与最近 1 轮记录的运行日志包（APAP-logs）"
                    onClick={() => void exportDiag()}
                  >
                    <Download className="size-3" />
                    {exportingDiag ? '正在打包…' : '导出运行日志'}
                  </Button>
                  <Button size="sm" variant="ghost" className="h-6 px-2 text-[11px]" disabled={logs.isFetching} onClick={() => void logs.refetch()}>
                    刷新
                  </Button>
                </div>
              </div>
              {diag && (diag.alerts.length > 0 || Object.keys(diag.counters).length > 0) && (
                <div className="mt-2 rounded-md border bg-background/60 p-2">
                  <div className="flex flex-wrap items-center gap-2 text-[11px]">
                    <span className={diag.error_count > 0 ? 'font-semibold text-destructive' : 'text-muted-foreground'}>
                      异常 {diag.error_count}
                    </span>
                    <span className={diag.warn_count > 0 ? 'font-semibold text-amber-500' : 'text-muted-foreground'}>
                      警告 {diag.warn_count}
                    </span>
                    {Object.entries(diag.counters).slice(0, 6).map(([ck, cv]) => (
                      <span key={ck} className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px]">
                        {ck}: {cv}
                      </span>
                    ))}
                  </div>
                  {diag.alerts.length > 0 && (
                    <ul className="mt-1.5 max-h-24 space-y-1 overflow-auto text-[11px]">
                      {diag.alerts.slice(0, 10).map((a) => (
                        <li
                          key={a.key}
                          className={`rounded px-1.5 py-0.5 font-mono ${
                            a.level === 'error'
                              ? 'bg-destructive/15 text-destructive'
                              : 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                          }`}
                        >
                          [{a.module}:{a.code} ×{a.count}] {a.message}
                          {a.exc ? ` · ${a.exc}` : ''}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
              {logs.error && (
                <p role="alert" className="mt-2 text-destructive">
                  读取日志失败：{logs.error.message}
                </p>
              )}
              <div className="mt-2 max-h-64 overflow-auto rounded-md bg-muted p-3 font-mono text-[11px] leading-relaxed select-text">
                {(() => {
                  const displayLines = onlyErrors
                    ? errLines
                    : (logs.data?.text ? logs.data.text.split('\n') : [])
                  if (!displayLines.length) {
                    return (
                      <span className="text-muted-foreground">
                        {onlyErrors
                          ? '当前日志尾部暂无异常或警告。'
                          : (logs.data?.note || (logs.isPending ? '读取日志…' : '暂无日志'))}
                      </span>
                    )
                  }
                  const lineTone = (line: string) => {
                    if (/\[ERROR\]|\[DIAG\]\[ERROR\]|Traceback|Exception|RuntimeError|安全停止|失败|拒绝/.test(line)) {
                      return 'text-red-500 dark:text-red-400 bg-red-500/10 rounded px-1 -mx-1 font-medium'
                    }
                    if (/\[WARN\]|\[DIAG\]\[WARN\]|降级|超时|撞墙|饱食度|原地接回|大地图重锚|中止|跳过/.test(line)) {
                      return 'text-amber-600 dark:text-amber-400 bg-amber-500/10 rounded px-1 -mx-1'
                    }
                    if (/转正确认|复核通过|自恢复完成|巡航完成/.test(line)) {
                      return 'text-emerald-600 dark:text-emerald-400'
                    }
                    return 'text-foreground/85'
                  }
                  return displayLines.map((line, idx) => (
                    <div key={idx} className={`whitespace-pre-wrap break-all ${lineTone(line)}`}>
                      {line || '\u00A0'}
                    </div>
                  ))
                })()}
              </div>
              {logs.data?.truncated && !onlyErrors && (
                <p className="mt-1 text-muted-foreground">仅显示最新尾部 300 行，完整记录请点击左侧打开输出目录。</p>
              )}
            </div>
          </div>
        </section>,
        document.body,
      )}
    </>
  )
}
