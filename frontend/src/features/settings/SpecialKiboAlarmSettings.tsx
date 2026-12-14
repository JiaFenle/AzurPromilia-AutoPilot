import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { api } from '@/lib/api'
import { useSpecialKiboAlarm, useSpecialKiboAlarmSet } from '@/lib/queries'

export function SpecialKiboAlarmSettings({ locked }: { locked: boolean }) {
  const query = useSpecialKiboAlarm()
  const save = useSpecialKiboAlarmSet()
  const [testing, setTesting] = useState(false)
  const [testError, setTestError] = useState<string | null>(null)
  const settings = query.data
  const repeatCount = settings?.repeat_count ?? 3
  const disabled = locked || !settings || settings.readonly || save.isPending
  const error = save.error ?? query.error

  const handleTest = async () => {
    setTesting(true)
    setTestError(null)
    try {
      await api.testSpecialKiboAlarmSound()
    } catch (err) {
      setTestError(err instanceof Error ? err.message : '试听失败')
    } finally {
      setTesting(false)
    }
  }

  const updateRepeatCount = (next: number) => {
    const clamped = Math.max(1, Math.min(10, Math.round(next)))
    if (clamped !== repeatCount) {
      save.mutate({ repeat_count: clamped })
    }
  }

  return (
    <section aria-labelledby="special-kibo-alarm" className="mt-5 space-y-3 border-t border-border/60 py-4">
      <div className="flex items-center justify-between gap-4">
        <div className="space-y-1">
          <h3 id="special-kibo-alarm" className="text-sm font-medium">特殊奇波提示音</h3>
          <p className="text-xs text-muted-foreground">发现已确认的特殊奇波时播放提示音。</p>
        </div>
        <Switch aria-labelledby="special-kibo-alarm" checked={settings?.enabled ?? false}
          disabled={disabled} onCheckedChange={(enabled) => save.mutate(enabled)} />
      </div>

      <div className="flex items-center justify-between gap-4">
        <label htmlFor="special-kibo-alarm-repeat" className="text-xs font-medium text-muted-foreground">
          播放次数（1～10 次，默认 3 次）
        </label>
        <div className="flex items-center gap-1.5">
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-8 w-8 px-0"
            disabled={disabled || repeatCount <= 1}
            onClick={() => updateRepeatCount(repeatCount - 1)}
            aria-label="减少播放次数"
          >
            -
          </Button>
          <Input
            id="special-kibo-alarm-repeat"
            type="number"
            min={1}
            max={10}
            step={1}
            disabled={disabled}
            className="h-8 w-16 text-center tabular-nums"
            value={repeatCount}
            onChange={(e) => {
              const v = parseInt(e.target.value, 10)
              if (Number.isFinite(v)) updateRepeatCount(v)
            }}
          />
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-8 w-8 px-0"
            disabled={disabled || repeatCount >= 10}
            onClick={() => updateRepeatCount(repeatCount + 1)}
            aria-label="增加播放次数"
          >
            +
          </Button>
        </div>
      </div>

      <div className="space-y-1.5">
        <label htmlFor="special-kibo-alarm-sound" className="text-xs font-medium">自选 MP3</label>
        <div className="flex items-center gap-2">
          <input id="special-kibo-alarm-sound" type="file" accept=".mp3,audio/mpeg" disabled={disabled}
            className="min-w-0 flex-1 rounded-md border border-border text-sm text-muted-foreground file:mr-3 file:border-0 file:bg-muted file:px-3 file:py-2 file:text-foreground disabled:opacity-50"
            onChange={(event) => {
              const file = event.currentTarget.files?.[0]
              event.currentTarget.value = ''
              if (file) save.mutate(file)
            }} />
          <Button type="button" size="sm" variant="outline" disabled={!settings || testing}
            onClick={() => void handleTest()}>{testing ? '播放中…' : '试听'}</Button>
          <Button type="button" size="sm" variant="outline" disabled={disabled || !settings?.filename}
            onClick={() => save.mutate('default')}>恢复默认</Button>
        </div>
        {settings && <p className="break-all text-xs text-muted-foreground">{settings.filename || `默认 · ${settings.default_name}`}</p>}
      </div>
      {(error || testError) && <p role="alert" className="text-xs text-destructive">{error?.message ?? testError}</p>}
    </section>
  )
}
