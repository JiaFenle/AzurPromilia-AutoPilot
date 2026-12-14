import { RotateCcw, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Segmented } from '@/components/ui/segmented'
import { Select } from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { Tip } from '@/components/ui/tooltip'
import { captureGameKey, captureGameMouseButton, captureHotkey, formatGameKeyLabel } from '@/lib/hotkey'
import { confirmAction, hasDialog } from '@/lib/dialogs'
import { ESC_RECOVERY_CONFIG_KEY, ESC_BYPASS_CONFIG_KEY } from '@/lib/config-visibility'
import { useConfigReset, useConfigSet } from '@/lib/queries'
import type { ConfigItem } from '@/lib/types'
import { cn } from '@/lib/utils'
import { confirmAllRouteLeave } from '@/stores/routeDraft'

/** 按后端 config_schema 的 type 渲染对应控件。任务配置页和巡航控制页共用。 */
export function ConfigControl({ item, className }: { item: ConfigItem; className?: string }) {
  const set = useConfigSet()
  return (
    <div className="min-w-0">
      <ControlValue
        item={item}
        save={async (value) => {
          if (item.key === '地图' && !(await confirmAllRouteLeave(false))) return
          set.mutate({ key: item.key, value })
        }}
        className={className}
      />
      {set.error && (
        <p role="alert" className="mt-1 text-xs text-destructive">
          配置保存失败：{set.error.message}
        </p>
      )}
    </div>
  )
}

function ControlValue({
  item,
  save,
  className,
}: {
  item: ConfigItem
  save: (value: unknown | ((current: unknown) => unknown)) => void
  className?: string
}) {
  switch (item.type) {
    case 'drop_down': {
      const options = item.options.map((value) => ({ value, label: item.option_labels?.[value] ?? value }))
      // 短选项用分段选择；航线失败处理的选项说明较长，仍使用下拉。
      const longLabels = item.key === '航线失败处理'
      if (!longLabels && !item.key.startsWith('_') && options.length > 1 && options.length <= 3)
        return (
          <Segmented
            aria-label={item.label}
            className={cn('min-w-[15rem]', className)}
            value={String(item.value ?? '')}
            onValueChange={save}
            options={options}
          />
        )
      return (
        <Select
          aria-label={item.label}
          className={cn('w-48', className)}
          value={String(item.value ?? '')}
          onValueChange={async (value) => {
            if (item.key === '游戏进程优先级' && value === '高') {
              if (hasDialog()) return
              const accepted = await confirmAction(
                '高优先级可能使其他程序或系统响应变慢。游戏重启后也会应用此设置。',
                { title: '将游戏进程优先级设为高？', confirmText: '确认设置' },
              )
              if (!accepted) return
            }
            save(value)
          }}
          options={options}
        />
      )
    }
    case 'bool':
      if (item.key === '游戏排除第一颗物理核心') {
        return (
          <Switch
            aria-label={item.label}
            checked={item.value === true}
            onCheckedChange={async (enabled) => {
              if (enabled) {
                if (hasDialog()) return
                const accepted = await confirmAction(
                  '开启后，APAP 将修改游戏的 CPU 亲和性，排除 CPU 0 所在物理核心的全部线程。可用线程减少可能导致掉帧或卡顿。游戏重启后会自动重新应用，关闭开关可恢复原设置。',
                  { title: '警告：AMD CPU 用户慎用', confirmText: '确认开启' },
                )
                if (!accepted) return
              }
              save(enabled)
            }}
          />
        )
      }
      if (item.key === ESC_RECOVERY_CONFIG_KEY || item.key === ESC_BYPASS_CONFIG_KEY) {
        return (
          <Segmented
            aria-label={item.label}
            className={className}
            value={item.value === true ? 'on' : 'off'}
            onValueChange={async (value) => {
              if (item.key === ESC_BYPASS_CONFIG_KEY && value === 'on') {
                if (item.value === true || hasDialog()) return
                const accepted = await confirmAction(
                  '这是实验性功能。即使 Esc 校验未通过，程序也可能在界面状态未知时继续操作。出发失败会重试一次，再失败跳过本线。落点未确认则直接跳过。设置会保留，直到你手动关闭。',
                  { title: '启用 跳过 Esc 熔断？', confirmText: '确认启用' },
                )
                if (!accepted) return
              }
              save(value === 'on')
            }}
            options={[
              { value: 'off', label: '关闭' },
              { value: 'on', label: '开启' },
            ]}
          />
        )
      }
      return <Switch aria-label={item.label} checked={Boolean(item.value)} onCheckedChange={save} />
    case 'int':
    case 'float':
      return item.key === 'B转身点按时长倍率' ? (
        <TapScaleInput item={item} onCommit={save} className={className} />
      ) : (
        <NumberInput item={item} onCommit={save} className={className} />
      )
    case 'multi_selection': {
      const cur = new Set(Array.isArray(item.value) ? (item.value as string[]) : [])
      const toggle = (opt: string, on: boolean) => {
        save((current: unknown) => {
          const next = new Set(Array.isArray(current) ? current : [])
          if (on) next.add(opt)
          else next.delete(opt)
          return item.options.filter((o) => next.has(o)) // 保持选项原始顺序
        })
      }
      return (
        <div className={cn('grid grid-cols-4 gap-x-3 gap-y-2', className)}>
          {item.options.map((opt) => (
            <label key={opt} className="flex cursor-pointer items-center gap-2 text-sm tabular-nums">
              <Checkbox checked={cur.has(opt)} onCheckedChange={(v) => toggle(opt, v === true)} />
              {opt}
            </label>
          ))}
        </div>
      )
    }
    case 'json':
      return <JsonInput item={item} onCommit={save} className={className} />
    case 'hotkey':
      return <HotkeyInput item={item} onCommit={save} className={className} />
    case 'game_key':
      return <GameKeyInput item={item} onCommit={save} className={className} />
    default:
      return <TextInput item={item} onCommit={save} className={className} />
  }
}

const formatJson = (value: unknown) => (value == null ? '{}' : JSON.stringify(value, null, 2))

/** JSON 对象：失焦才解析，非法内容保留在草稿里提示，不写配置。 */
function JsonInput({
  item,
  onCommit,
  className,
}: {
  item: ConfigItem
  onCommit: (v: Record<string, unknown>) => void
  className?: string
}) {
  const [draft, setDraft] = useState(formatJson(item.value))
  const [error, setError] = useState('')
  useEffect(() => {
    setDraft(formatJson(item.value))
    setError('')
  }, [item.value])
  const commit = () => {
    let parsed: unknown
    try {
      parsed = JSON.parse(draft.trim() || '{}')
    } catch {
      return setError('不是有效的 JSON')
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return setError('需要 JSON 对象 {…}')
    setError('')
    if (JSON.stringify(parsed) !== JSON.stringify(item.value ?? {})) onCommit(parsed as Record<string, unknown>)
  }
  return (
    <div className={cn('w-72', className)}>
      <textarea
        aria-label={item.label}
        aria-invalid={error ? true : undefined}
        spellCheck={false}
        rows={Math.min(8, Math.max(2, draft.split('\n').length))}
        className="w-full resize-y rounded-lg border border-input bg-card px-3 py-2 font-mono text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring aria-[invalid=true]:border-destructive"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
      />
      {error && (
        <p role="alert" className="mt-1 text-xs text-destructive">
          {error}，未保存
        </p>
      )}
    </div>
  )
}

/** 数字输入：失焦或回车才提交，避免每次按键都写配置。 */
function NumberInput({
  item,
  onCommit,
  className,
}: {
  item: ConfigItem
  onCommit: (v: number) => void
  className?: string
}) {
  const [draft, setDraft] = useState(String(item.value ?? ''))
  useEffect(() => setDraft(String(item.value ?? '')), [item.value])
  const commit = () => {
    let n = item.type === 'int' ? parseInt(draft, 10) : parseFloat(draft)
    if (!Number.isFinite(n)) return setDraft(String(item.value ?? ''))
    if (item.min != null) n = Math.max(item.min, n)
    if (item.max != null) n = Math.min(item.max, n)
    if (n !== item.value) onCommit(n)
    setDraft(String(n))
  }
  return (
    <Input
      aria-label={item.label}
      type="number"
      inputMode="decimal"
      className={cn('w-32 text-right', className)}
      value={draft}
      min={item.min ?? undefined}
      max={item.max ?? undefined}
      step={item.step || (item.type === 'int' ? 1 : 0.1)}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => e.key === 'Enter' && (e.currentTarget as HTMLInputElement).blur()}
    />
  )
}

/** 新转身试用的倍率不截断、不按步长取整；当前保存值始终显示换算秒数。 */
function TapScaleInput({
  item,
  onCommit,
  className,
}: {
  item: ConfigItem
  onCommit: (v: number) => void
  className?: string
}) {
  const [draft, setDraft] = useState(String(item.value ?? ''))
  const [error, setError] = useState('')
  useEffect(() => {
    setDraft(String(item.value ?? ''))
    setError('')
  }, [item.value])
  const validScale = (value: unknown): value is number =>
    typeof value === 'number' && Number.isFinite(value) && value >= 0.6 && value <= 1.6
  const commit = () => {
    const value = draft.trim() === '' ? NaN : Number(draft)
    if (!validScale(value)) return setError('请输入0.60～1.60的有限数值，未保存')
    setError('')
    if (value !== item.value) onCommit(value)
    setDraft(String(value))
  }
  return (
    <div className={cn('w-40', className)}>
      <Input
        aria-label={item.label}
        aria-invalid={error ? true : undefined}
        type="number"
        inputMode="decimal"
        className="w-full text-right tabular-nums"
        value={draft}
        min={item.min ?? 0.6}
        max={item.max ?? 1.6}
        step={item.step || 0.05}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') e.currentTarget.blur()
          if (e.key === 'Escape') {
            setDraft(String(item.value ?? ''))
            setError('')
          }
        }}
      />
      {validScale(item.value) && (
        <p className="mt-1 text-right text-xs tabular-nums text-muted-foreground">
          {item.value.toFixed(2)}×≈{(0.35 * item.value).toFixed(2)}秒
        </p>
      )}
      {error && (
        <p role="alert" className="mt-1 text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}

/** 按键绑定：聚焦后按下组合即提交；Esc 取消，× 清空（= 关闭）。 */
function HotkeyInput({
  item,
  onCommit,
  className,
}: {
  item: ConfigItem
  onCommit: (v: string) => void
  className?: string
}) {
  const [listening, setListening] = useState(false)
  const [error, setError] = useState('')
  const value = String(item.value ?? '')
  return (
    <div className={cn('w-56', className)}>
      <div className="flex items-center gap-1">
        <Input
          aria-label={item.label}
          readOnly
          className={cn('cursor-pointer text-center font-mono', listening && 'ring-2 ring-ring')}
          value={listening ? '' : value}
          placeholder={listening ? '按下组合键…（Esc 取消）' : '未设置（关闭）'}
          onFocus={() => {
            setListening(true)
            setError('')
          }}
          onBlur={() => setListening(false)}
          onKeyDown={(e) => {
            if (e.key === 'Tab') return
            e.preventDefault() // 绑定期间不让 F5/Ctrl+W 等触发浏览器动作
            const result = captureHotkey(e)
            if (result.kind === 'pending') return
            if (result.kind === 'invalid') return setError(result.reason)
            setError('')
            if (result.kind === 'bound' && result.value !== value) onCommit(result.value)
            e.currentTarget.blur()
          }}
        />
        {value && (
          <Tip content="清除（关闭此快捷键）">
            <Button variant="ghost" size="icon-sm" aria-label="清除热键" onClick={() => onCommit('')}>
              <X />
            </Button>
          </Tip>
        )}
      </div>
      {error && (
        <p role="alert" className="mt-1 text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}

/** 游戏内单键绑定：聚焦后按下任意单键或鼠标侧键即提交；Esc 取消。 */
function GameKeyInput({
  item,
  onCommit,
  className,
}: {
  item: ConfigItem
  onCommit: (v: string) => void
  className?: string
}) {
  const [listening, setListening] = useState(false)
  const [error, setError] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const value = String(item.value ?? item.default ?? '')
  const commitKey = (next: string) => {
    setError('')
    if (next !== value.toLowerCase()) onCommit(next)
    inputRef.current?.blur()
  }
  return (
    <div className={cn('w-44', className)}>
      <Input
        ref={inputRef}
        aria-label={item.label}
        readOnly
        className={cn(
          'cursor-pointer text-center font-mono font-medium',
          listening && 'ring-2 ring-ring',
        )}
        value={listening ? '' : formatGameKeyLabel(value)}
        placeholder={listening ? '按键或鼠标键…（Esc 取消）' : '未设置'}
        onFocus={() => {
          setListening(true)
          setError('')
        }}
        onBlur={() => setListening(false)}
        onMouseDown={(e) => {
          if (!listening) return
          const res = captureGameMouseButton(e.button)
          if (res?.kind === 'bound') {
            e.preventDefault()
            e.stopPropagation()
            commitKey(res.value)
          }
        }}
        onContextMenu={(e) => {
          if (listening) {
            e.preventDefault()
            e.stopPropagation()
          }
        }}
        onAuxClick={(e) => {
          if (e.button === 3 || e.button === 4) {
            e.preventDefault()
            e.stopPropagation()
          }
        }}
        onKeyDown={(e) => {
          e.preventDefault()
          const result = captureGameKey(e)
          if (result.kind === 'pending') return
          if (result.kind === 'invalid') return setError(result.reason)
          setError('')
          if (result.kind === 'bound') commitKey(result.value)
          else e.currentTarget.blur()
        }}
      />
      {listening && (
        <div className="mt-1 flex flex-wrap items-center justify-center gap-1">
          {([
            ['lbutton', '左键'],
            ['rbutton', '右键'],
            ['xbutton1', '侧键1'],
            ['xbutton2', '侧键2'],
          ] as const).map(([code, label]) => (
            <button
              key={code}
              type="button"
              onMouseDown={(e) => {
                e.preventDefault()
                commitKey(code)
              }}
              className="rounded border border-border/70 bg-muted/60 px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground transition-colors hover:bg-primary/15 hover:text-primary"
            >
              {label}
            </button>
          ))}
        </div>
      )}
      {error && (
        <p role="alert" className="mt-1 text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}

function TextInput({
  item,
  onCommit,
  className,
}: {
  item: ConfigItem
  onCommit: (v: string) => void
  className?: string
}) {
  const [draft, setDraft] = useState(String(item.value ?? ''))
  useEffect(() => setDraft(String(item.value ?? '')), [item.value])
  return (
    <Input
      aria-label={item.label}
      className={cn('w-56', className)}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => draft !== item.value && onCommit(draft)}
      onKeyDown={(e) => e.key === 'Enter' && (e.currentTarget as HTMLInputElement).blur()}
    />
  )
}

/** 设置行：标题 + 说明 + 控件 + 恢复默认。 */
export function ConfigRow({ item }: { item: ConfigItem }) {
  const reset = useConfigReset()
  const changed = JSON.stringify(item.value) !== JSON.stringify(item.default)
  const wide = item.type === 'multi_selection'
  return (
    <div className={cn('flex gap-6 border-b border-border/60 py-4 last:border-0', wide ? 'flex-col' : 'items-center')}>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 text-sm font-medium">
          {item.label}
          {changed && <span className="size-1.5 rounded-full bg-primary" title="已修改" />}
        </div>
        {item.desc && <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{item.desc}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <Tip content="恢复默认">
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="恢复默认"
            className={cn(!changed && 'invisible')}
            onClick={() => reset.mutate(item.key)}
          >
            <RotateCcw />
          </Button>
        </Tip>
        <div>
          <ConfigControl item={item} />
          {reset.error && (
            <p role="alert" className="mt-1 text-xs text-destructive">
              恢复默认失败：{reset.error.message}
            </p>
          )}
        </div>
      </div>
    </div>
  )
}
