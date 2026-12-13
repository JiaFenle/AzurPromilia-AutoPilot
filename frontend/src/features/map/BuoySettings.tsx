import { Tip } from '@/components/ui/tooltip'
import { isTaskActive } from '@/lib/patrol-state'
import { useHealth, useUiPreferences, useUiPreferencesSet } from '@/lib/queries'
import { useEngine } from '@/stores/engine'
import { useUi } from '@/stores/ui'

/** 巡航设置气泡里的常驻 YOLO 识别开关；旧「常驻浮标识别」锚点法已退役。 */
export function BuoySettings() {
  const query = useUiPreferences()
  const write = useUiPreferencesSet()
  const health = useHealth()
  const yoloOn = useUi((s) => s.persistentYolo)
  const active = useEngine((s) => isTaskActive(s.snapshot) || s.snapshot.recording_active === true)
  const connected = useEngine((s) => s.connected)
  const disabled = active || write.isPending || !connected || !health.data || !query.data
  return (
    <div className="flex min-w-0 flex-col gap-3" aria-label="常驻YOLO识别设置">
      <div className="flex items-center justify-between gap-3">
        <Tip content="实时显示 YOLO 检测到的浮标/血条/锁定/奇波环（只显示，不参与控制）" side="top">
          <span className="cursor-default whitespace-nowrap text-xs font-medium text-foreground">常驻YOLO识别</span>
        </Tip>
        <button
          type="button"
          aria-label="常驻YOLO识别"
          aria-pressed={yoloOn}
          disabled={disabled}
          onClick={() => write.mutate({ persistent_yolo: !yoloOn })}
          className={`shrink-0 cursor-pointer rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
            yoloOn
              ? 'border-emerald-500/45 bg-emerald-500/20 text-emerald-700 dark:text-emerald-400'
              : 'border-transparent bg-transparent text-foreground hover:bg-muted'
          }`}
        >
          {yoloOn ? '开' : '关'}
        </button>
      </div>
      {write.error && (
        <p role="alert" className="text-[11px] text-destructive">
          {write.error.message}
        </p>
      )}
    </div>
  )
}
