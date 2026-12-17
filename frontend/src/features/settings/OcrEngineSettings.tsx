import { Segmented } from '@/components/ui/segmented'
import { useUiPreferences, useUiPreferencesSet } from '@/lib/queries'

type OcrEngineMode = 'hybrid' | 'windows' | 'onnx'

const OCR_ENGINE_OPTIONS: { value: OcrEngineMode; label: string }[] = [
  { value: 'hybrid', label: '智能混合（推荐）' },
  { value: 'windows', label: 'Windows OCR' },
  { value: 'onnx', label: 'PP-OCRv5' },
]

const OCR_ENGINE_DESC: Record<OcrEngineMode, string> = {
  hybrid: '优先调用系统内置 Windows OCR 提速（零模型启动耗时），遇到极小数字、3D 描边字或系统缺少中文语言包时自动回退内置 PP-OCRv5 兜底。',
  windows: '全部文字优先使用 Windows 系统自带 OCR，不主动加载内置模型以降低内存与 CPU 占用（若系统缺少语言包仍会自动回退）。',
  onnx: '全部文字使用内置 PP-OCRv5（OpenVINO 多线程加速），适合无 Windows 语言包环境或需要对照基准时使用。',
}

export function OcrEngineSettings() {
  const query = useUiPreferences()
  const save = useUiPreferencesSet()
  const data = query.data
  const raw = data?.preferences.ocr_engine
  const value: OcrEngineMode = raw === 'windows' || raw === 'onnx' ? raw : 'hybrid'
  const disabled = !data || save.isPending
  const error = save.error ?? query.error

  return (
    <section aria-labelledby="ocr-engine-setting" className="mt-4 space-y-2 border-t border-border/60 py-4">
      <div className="space-y-1">
        <h3 id="ocr-engine-setting" className="text-sm font-medium">文字识别引擎（OCR）</h3>
        <p className="text-xs leading-relaxed text-muted-foreground">
          {OCR_ENGINE_DESC[value]}
        </p>
      </div>
      <Segmented
        aria-labelledby="ocr-engine-setting"
        className="flex-wrap"
        value={value}
        options={OCR_ENGINE_OPTIONS.map((opt) => ({ ...opt, disabled }))}
        onValueChange={(next) => {
          if (next === 'hybrid' || next === 'windows' || next === 'onnx') {
            save.mutate({ ocr_engine: next })
          }
        }}
      />
      {data?.readonly && (
        <p role="status" className="text-xs text-muted-foreground">
          演示模式：未连接游戏，修改仅对当前会话生效，未写盘。
        </p>
      )}
      {error && <p role="alert" className="text-xs text-destructive">{error.message}</p>}
    </section>
  )
}
