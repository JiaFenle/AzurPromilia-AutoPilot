import { Switch } from '@/components/ui/switch'
import { useUiPreferences, useUiPreferencesSet } from '@/lib/queries'

export function BackgroundAutoMuteSettings() {
  const query = useUiPreferences()
  const save = useUiPreferencesSet()
  const data = query.data
  const enabled = data?.preferences.background_auto_mute === true
  const disabled = !data || save.isPending
  const error = save.error ?? query.error

  return (
    <section aria-labelledby="background-auto-mute" className="mt-5 space-y-2 border-t border-border/60 py-4">
      <div className="flex items-center justify-between gap-4">
        <div className="space-y-1">
          <h3 id="background-auto-mute" className="text-sm font-medium">后台自动静音</h3>
          <p className="text-xs leading-relaxed text-muted-foreground">
            游戏窗口切到后台时自动静音游戏进程，切回前台、关闭开关或退出 APAP 时自动恢复；打开 APAP 即全局生效，不影响特殊奇波提示音，且尊重手动静音。
          </p>
        </div>
        <Switch
          aria-labelledby="background-auto-mute"
          checked={enabled}
          disabled={disabled}
          onCheckedChange={(checked) => save.mutate({ background_auto_mute: checked })}
        />
      </div>
      {data?.readonly && (
        <p role="status" className="text-xs text-muted-foreground">
          演示模式：未连接游戏，修改仅对当前会话生效，未写盘。
        </p>
      )}
      {error && <p role="alert" className="text-xs text-destructive">{error.message}</p>}
    </section>
  )
}
