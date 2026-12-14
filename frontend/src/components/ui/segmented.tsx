import type { ReactNode } from 'react'
import { ToggleGroup } from 'radix-ui'
import { cn } from '@/lib/utils'

/** 分段选择（2–4 个互斥选项）。选项多于 4 个时改用 Select。 */
export function Segmented({
  value,
  onValueChange,
  onSameValueClick,
  options,
  className,
  compact,
  'aria-label': ariaLabel,
}: {
  value: string
  onValueChange: (v: string) => void
  onSameValueClick?: (v: string) => void
  options: { value: string; label: ReactNode; hint?: string; disabled?: boolean }[]
  className?: string
  compact?: boolean
  'aria-label'?: string
}) {
  return (
    <ToggleGroup.Root
      type="single"
      aria-label={ariaLabel}
      value={value}
      // Radix 再次点击已选项会传空串，这里忽略，保证始终有一个选中
      onValueChange={(v) => v && onValueChange(v)}
      className={cn('grid auto-cols-fr grid-flow-col gap-1 rounded-xl bg-muted p-1', className)}
    >
      {options.map((o) => (
        <ToggleGroup.Item
          key={o.value}
          value={o.value}
          title={o.hint}
          disabled={o.disabled}
          onClick={() => {
            if (o.value === value && !o.disabled) onSameValueClick?.(o.value)
          }}
          className={cn(
            'rounded-lg px-3 text-[13px] text-muted-foreground transition-all outline-none',
            compact ? 'h-7 px-1.5 text-[11px]' : 'h-8',
            'hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-45',
            'data-[state=on]:bg-card data-[state=on]:font-medium data-[state=on]:text-foreground data-[state=on]:shadow-sm',
          )}
        >
          {o.label}
        </ToggleGroup.Item>
      ))}
    </ToggleGroup.Root>
  )
}
