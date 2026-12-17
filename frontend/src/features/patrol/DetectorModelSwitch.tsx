import { useQueryClient } from '@tanstack/react-query'
import { Select } from '@/components/ui/select'
import { useSpecialIconModel, useUiPreferencesSet } from '@/lib/queries'
import type { SpecialIconModelId } from '@/lib/types'

const MODEL_OPTIONS: { value: SpecialIconModelId; label: string }[] = [
  { value: 'profile_v1', label: '轻量精准（默认推荐）' },
  { value: 'experimental_int8', label: '新-int8 · v4' },
  { value: 'experimental', label: '新-fp32 · v4（高精度）' },
  { value: 'existing', label: '老版本 CNN' },
]

/** 识别模型切换：巡航与刷闪通用的基础识别模型；实验模型 IR 缺失或加载失败时明确显示回退现有模型。 */
export function DetectorModelSwitch({ locked }: { locked: boolean }) {
  const query = useSpecialIconModel()
  const write = useUiPreferencesSet()
  const qc = useQueryClient()
  const status = query.data
  const selected: SpecialIconModelId = status?.selected ?? 'profile_v1'
  const effective: SpecialIconModelId = status?.effective ?? 'profile_v1'
  const disabled = locked || query.isPending || write.isPending
  const fallback = status !== undefined && selected !== 'existing' && effective === 'existing'

  const change = (value: string) => {
    if (!MODEL_OPTIONS.some((option) => option.value === value) || value === selected) return
    write.mutate({ special_icon_model: value as SpecialIconModelId }, {
      onSuccess: () => { void qc.invalidateQueries({ queryKey: ['special-icon-model'] }) },
    })
  }

  return (
    <section aria-label="基础识别模型" className="rounded-xl border border-border/60 bg-muted/25 px-3 py-2.5">
      <div className="flex items-center justify-between gap-3">
        <span className="flex-1 whitespace-nowrap text-xs font-medium text-foreground">基础识别模型</span>
        <Select
          aria-label="基础识别模型"
          className="h-8 w-52 shrink-0 text-xs"
          value={selected}
          onValueChange={change}
          disabled={disabled}
          options={MODEL_OPTIONS}
        />
      </div>
      <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
        上述 4 个档位为巡航与刷闪通用的基础识别方案（默认「轻量精准」特征模板，低开销高精度，可按需切换）。下方 YOLO 增强为独立开关。
      </p>
      {fallback && (
        <p role="status" className="mt-1.5 rounded-lg border border-warning/25 bg-warning/[0.06] px-2.5 py-1.5 text-[11px] text-warning">
          实验模型未就绪，当前回退现有模型
        </p>
      )}
      {locked && <p className="mt-1.5 text-[11px] text-muted-foreground">运行中不可切换</p>}
      {query.error && <p role="alert" className="mt-1.5 text-[11px] text-warning">识别模型状态读取失败，请刷新页面重试。</p>}
      {write.error && <p role="alert" className="mt-1.5 text-[11px] text-destructive">切换失败：{write.error.message}</p>}
    </section>
  )
}
