import { cn } from '@/lib/utils'
import { PRODUCT_VERSION, PRODUCT_WORDMARK } from '@/lib/product'

/** 沿用原版系统字体与紧凑字重，只以相近品牌色区分两行；版本胶囊可选显示。 */
export function BrandWordmark({
  className,
  large = false,
  showVersion = true,
}: {
  className?: string
  large?: boolean
  showVersion?: boolean
}) {
  return (
    <div
      role="img"
      aria-label={`${PRODUCT_WORDMARK.join(' / ')}${showVersion ? ` ${PRODUCT_VERSION}` : ''}`}
      className={cn('font-sans font-semibold tracking-tight leading-tight', large ? 'text-xl' : 'text-base', className)}
    >
      <div aria-hidden="true" className="text-brand">{PRODUCT_WORDMARK[0]}</div>
      <div aria-hidden="true" className="flex items-center gap-1.5 text-[color:var(--brand-secondary)]">
        <span>{PRODUCT_WORDMARK[1]}</span>
        {showVersion && (
          <span className="rounded-full border border-border/80 bg-muted/80 px-1.5 py-0.5 font-mono text-[10px] font-medium leading-none text-muted-foreground">
            {PRODUCT_VERSION}
          </span>
        )}
      </div>
    </div>
  )
}
