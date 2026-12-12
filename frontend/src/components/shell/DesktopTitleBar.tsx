import { useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Copy, Minus, Square, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { CloudGame } from './CloudGame'
import { useHealth, useWindowCommand, useWindowState } from '@/lib/queries'

/** 仅原生宿主显示；使用 Win32 原生 WM_NCLBUTTONDOWN 拖动，避免 pywebview JS 拖动状态久用后卡死。 */
export function DesktopTitleBar() {
  const health = useHealth()
  const native = Boolean(health.data?.native_window)
  const state = useWindowState(native)
  const command = useWindowCommand()
  const queryClient = useQueryClient()
  // 双击标题栏/拖拽贴边由系统直接改变窗口状态，没有经过按钮；用尺寸变化回查一次状态。
  useEffect(() => {
    if (!native) return
    let timer = 0
    const sync = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        void queryClient.invalidateQueries({ queryKey: ['desktop-window-state'] })
      }, 150)
    }
    window.addEventListener('resize', sync)
    return () => {
      window.clearTimeout(timer)
      window.removeEventListener('resize', sync)
    }
  }, [native, queryClient])
  if (!native) return null
  const maximized = Boolean(state.data?.maximized)
  const resizeEdges: readonly {
    action: 'resize-n' | 'resize-s' | 'resize-e' | 'resize-w' | 'resize-ne' | 'resize-nw' | 'resize-se' | 'resize-sw'
    className: string
  }[] = [
    { action: 'resize-n', className: 'top-0 left-2 right-2 h-1.5 cursor-ns-resize' },
    { action: 'resize-s', className: 'bottom-0 left-2 right-2 h-1.5 cursor-ns-resize' },
    { action: 'resize-w', className: 'top-2 bottom-2 left-0 w-1.5 cursor-ew-resize' },
    { action: 'resize-e', className: 'top-2 bottom-2 right-0 w-1.5 cursor-ew-resize' },
    { action: 'resize-nw', className: 'top-0 left-0 size-2.5 cursor-nwse-resize' },
    { action: 'resize-ne', className: 'top-0 right-0 size-2.5 cursor-nesw-resize' },
    { action: 'resize-sw', className: 'bottom-0 left-0 size-2.5 cursor-nesw-resize' },
    { action: 'resize-se', className: 'bottom-0 right-0 size-2.5 cursor-nwse-resize' },
  ]
  return (
    <>
      {!maximized &&
        resizeEdges.map((edge) => (
          <div
            key={edge.action}
            aria-hidden="true"
            className={`fixed z-[9999] select-none ${edge.className}`}
            onMouseDown={(e) => {
              if (e.button === 0) {
                e.preventDefault()
                void api.windowCommand(edge.action).catch(() => {})
              }
            }}
          />
        ))}
      <header className="flex h-8 shrink-0 items-center bg-chrome text-xs" data-desktop-titlebar>
      <div
        className="h-full min-w-0 flex-1 select-none"
        aria-hidden="true"
        onMouseDown={(e) => {
          if (e.button === 0 && e.detail === 1) {
            e.preventDefault()
            void api.windowCommand('drag').catch(() => {})
          }
        }}
        onDoubleClick={() => command.mutate('maximize')}
      />
      {health.data?.cloud_game_available && <CloudGame />}
      <div className="flex h-full items-center">
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="最小化窗口"
          title="最小化"
          disabled={command.isPending}
          onClick={() => command.mutate('minimize')}
        >
          <Minus className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={maximized ? '还原窗口' : '最大化窗口'}
          title={maximized ? '还原' : '最大化'}
          disabled={command.isPending}
          onClick={() => command.mutate('maximize')}
        >
          {maximized ? <Copy className="size-3" /> : <Square className="size-3" />}
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="关闭窗口"
          title="关闭"
          className="hover:bg-destructive/15 hover:text-destructive"
          disabled={command.isPending}
          onClick={() => command.mutate('close')}
        >
          <X className="size-3.5" />
        </Button>
      </div>
      {command.error && (
        <span role="alert" className="px-2 text-destructive">
          {command.error.message}
        </span>
      )}
    </header>
    </>
  )
}
