import { useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { cn } from '@/lib/utils'
import { useUi } from '@/stores/ui'
import { api } from '@/lib/api'
import { CloudGame } from './CloudGame'
import { useHealth, useWindowCommand, useWindowState } from '@/lib/queries'

const ICON_PROPS = {
  width: 12,
  height: 12,
  viewBox: '0 0 12 12',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.15,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true as const,
}

function PinGlyph({ pinned }: { pinned: boolean }) {
  return (
    <svg
      width={15}
      height={15}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.25}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden={true}
      className={cn('transition-transform duration-150', pinned ? 'rotate-0' : 'rotate-45')}
    >
      <path d="M5.25 2.25h5.5l-.7 4.25 1.95 1.75v.75H4v-.75L5.95 6.5l-.7-4.25Z" />
      <path d="M8 9v5" />
    </svg>
  )
}

function MinimizeGlyph() {
  return (
    <svg {...ICON_PROPS}>
      <path d="M1.75 6h8.5" />
    </svg>
  )
}

function MaximizeGlyph() {
  return (
    <svg {...ICON_PROPS}>
      <rect x="1.75" y="1.75" width="8.5" height="8.5" rx="1.25" />
    </svg>
  )
}

function RestoreGlyph() {
  return (
    <svg {...ICON_PROPS}>
      <rect x="1.75" y="3.25" width="7" height="7" rx="1.1" />
      <path d="M3.5 3.25V2.6a1.1 1.1 0 0 1 1.1-1.1h4.8a1.1 1.1 0 0 1 1.1 1.1v4.8a1.1 1.1 0 0 1-1.1 1.1h-.65" />
    </svg>
  )
}

function CloseGlyph() {
  return (
    <svg {...ICON_PROPS}>
      <path d="M2.25 2.25l7.5 7.5M9.75 2.25l-7.5 7.5" />
    </svg>
  )
}

const WIN_BTN =
  'inline-flex h-full w-11 items-center justify-center rounded-none text-foreground/80 transition-colors hover:bg-foreground/[0.06] hover:text-foreground focus-visible:outline-none disabled:pointer-events-none disabled:opacity-50'

/** 仅原生宿主显示；使用 Win32 原生 WM_NCLBUTTONDOWN 拖动，避免 pywebview JS 拖动状态久用后卡死。 */
export function DesktopTitleBar() {
  const health = useHealth()
  const native = Boolean(health.data?.native_window)
  const state = useWindowState(native)
  const command = useWindowCommand()
  const queryClient = useQueryClient()
  const pinnedMode = useUi((s) => s.pinnedMode)
  const setPinnedMode = useUi((s) => s.setPinnedMode)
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
  const alwaysOnTop = Boolean(state.data?.always_on_top)
  const pinned = alwaysOnTop || pinnedMode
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
      <header className="flex h-9 shrink-0 items-center bg-chrome text-xs" data-desktop-titlebar>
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
        <div className="flex h-full items-stretch">
          <button
            type="button"
            aria-label={pinned ? '退出小地图模式' : '小地图模式'}
            title={pinned ? '退出小地图模式' : '小地图模式'}
            className={cn(
              WIN_BTN,
              pinned && 'bg-primary/12 text-primary hover:bg-primary/18 hover:text-primary',
            )}
            disabled={command.isPending}
            onClick={() =>
              command.mutate('pin', {
                onSuccess: (res) => {
                  if (res.ok) setPinnedMode(Boolean(res.always_on_top))
                },
              })
            }
          >
            <PinGlyph pinned={pinned} />
          </button>
          <button
            type="button"
            className={WIN_BTN}
            aria-label="最小化窗口"
            title="最小化"
            disabled={command.isPending}
            onClick={() => command.mutate('minimize')}
          >
            <MinimizeGlyph />
          </button>
          <button
            type="button"
            className={WIN_BTN}
            aria-label={maximized ? '还原窗口' : '最大化窗口'}
            title={maximized ? '还原' : '最大化'}
            disabled={command.isPending}
            onClick={() => command.mutate('maximize')}
          >
            {maximized ? <RestoreGlyph /> : <MaximizeGlyph />}
          </button>
          <button
            type="button"
            aria-label="关闭窗口"
            title="关闭"
            className={cn(WIN_BTN, 'hover:bg-destructive/15 hover:text-destructive')}
            disabled={command.isPending}
            onClick={() => command.mutate('close')}
          >
            <CloseGlyph />
          </button>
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
