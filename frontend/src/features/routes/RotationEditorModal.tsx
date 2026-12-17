import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, RotateCcw, Sparkles, Trash2, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Segmented } from '@/components/ui/segmented'
import type { FarmProfile } from '@/lib/types'
import { loadSavedRotationPrefs } from './FarmProfileEditor'

interface PaletteItem {
  token: string
  label: string
  group: 'char' | 'skill' | 'util'
}

const FULL_PALETTE: PaletteItem[] = [
  { token: '1', label: '切1', group: 'char' },
  { token: '2', label: '切2', group: 'char' },
  { token: '3', label: '切3', group: 'char' },
  { token: 'q', label: 'Q', group: 'skill' },
  { token: 'e', label: 'E', group: 'skill' },
  { token: 'r', label: 'R', group: 'skill' },
  { token: 'lmb', label: '平A', group: 'skill' },
  { token: 'lmb_hold', label: '重击', group: 'skill' },
  { token: 'shift', label: 'Shift', group: 'util' },
  { token: 'f', label: 'F', group: 'util' },
  { token: 'wait05', label: '停0.5s', group: 'util' },
  { token: 'wait1', label: '停1s', group: 'util' },
]

const FILLER_PALETTE: PaletteItem[] = [
  { token: 'lmb', label: '平A', group: 'skill' },
  { token: 'lmb_hold', label: '重击', group: 'skill' },
  { token: 'wait:0.2', label: '停0.2s', group: 'util' },
  { token: 'wait05', label: '停0.5s', group: 'util' },
  { token: 'wait1', label: '停1s', group: 'util' },
]

const TOKEN_LABELS: Record<string, string> = {
  '1': '切1',
  '2': '切2',
  '3': '切3',
  q: 'Q',
  e: 'E',
  r: 'R',
  lmb: '平A',
  lmb_hold: '重击',
  shift: 'Shift',
  f: 'F',
  wait05: '停0.5s',
  wait1: '停1s',
}

function formatToken(tok: string) {
  if (TOKEN_LABELS[tok]) return TOKEN_LABELS[tok]
  if (tok.startsWith('wait:')) return `停${tok.slice(5)}s`
  return tok.toUpperCase()
}

function tokenTone(tok: string) {
  if (tok === '1') return 'border-emerald-500/40 bg-emerald-500/12 text-emerald-700 dark:text-emerald-300'
  if (tok === '2') return 'border-sky-500/40 bg-sky-500/12 text-sky-700 dark:text-sky-300'
  if (tok === '3') return 'border-violet-500/40 bg-violet-500/12 text-violet-700 dark:text-violet-300'
  if (tok === 'lmb_hold' || tok === 'r') return 'border-amber-500/40 bg-amber-500/15 text-amber-700 dark:text-amber-300'
  if (tok === 'e' || tok === 'q') return 'border-primary/40 bg-primary/10 text-primary'
  if (tok.startsWith('wait')) return 'border-border bg-muted/70 text-muted-foreground'
  return 'border-border bg-background text-foreground'
}

/** 统一可视化步骤条编辑器（普通排轴与智能滚键盘单角色短轴完全同款：支持点击选中、定点插入、点击删除、左右移位、自定义延迟） */
function SequenceEditor({
  title,
  hint,
  tokens,
  maxLen,
  palette,
  disabledTokens,
  onChange,
}: {
  title: string
  hint?: string
  tokens: string[]
  maxLen: number
  palette: PaletteItem[]
  disabledTokens?: Set<string>
  onChange: (next: string[]) => void
}) {
  const [selectedIdx, setSelectedIdx] = useState<number | null>(null)
  const [customWait, setCustomWait] = useState('0.3')

  const validSel = selectedIdx !== null && selectedIdx >= 0 && selectedIdx < tokens.length ? selectedIdx : null

  const insertToken = (tok: string) => {
    if (tokens.length >= maxLen) return
    const next = [...tokens]
    if (validSel !== null) {
      next.splice(validSel + 1, 0, tok)
      onChange(next)
      setSelectedIdx(validSel + 1)
    } else {
      next.push(tok)
      onChange(next)
      setSelectedIdx(next.length - 1)
    }
  }

  const removeAt = (idx: number) => {
    const next = tokens.filter((_, i) => i !== idx)
    onChange(next)
    if (validSel === null) return
    if (next.length === 0) setSelectedIdx(null)
    else if (validSel === idx) setSelectedIdx(Math.max(0, idx - 1))
    else if (validSel > idx) setSelectedIdx(validSel - 1)
  }

  const moveSelected = (delta: -1 | 1) => {
    if (validSel === null) return
    const target = validSel + delta
    if (target < 0 || target >= tokens.length) return
    const next = [...tokens]
    const [item] = next.splice(validSel, 1)
    next.splice(target, 0, item)
    onChange(next)
    setSelectedIdx(target)
  }

  const insertCustomWait = () => {
    const v = Number(customWait)
    if (!Number.isFinite(v) || v < 0.05 || v > 10) return
    const rounded = Math.round(v * 100) / 100
    insertToken(`wait:${rounded}`)
  }

  return (
    <div className="space-y-2.5 rounded-xl border bg-muted/20 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-foreground">{title}</span>
          <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
            {tokens.length} / {maxLen} 步
          </span>
          {validSel !== null ? (
            <span className="text-[11px] text-primary">当前将在第 #{validSel + 1} 步后插入</span>
          ) : (
            hint && <span className="text-[11px] text-muted-foreground">{hint}</span>
          )}
        </div>
        <div className="flex items-center gap-1">
          <Button
            size="sm"
            variant="ghost"
            className="h-6 px-1.5 text-[11px]"
            disabled={validSel === null || validSel <= 0}
            title="左移选中步骤"
            onClick={() => moveSelected(-1)}
          >
            <ArrowLeft className="size-3" />
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-6 px-1.5 text-[11px]"
            disabled={validSel === null || validSel >= tokens.length - 1}
            title="右移选中步骤"
            onClick={() => moveSelected(1)}
          >
            <ArrowRight className="size-3" />
          </Button>
          {validSel !== null && (
            <Button
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[11px] text-muted-foreground"
              onClick={() => setSelectedIdx(null)}
            >
              追加到末尾
            </Button>
          )}
          <Button
            size="sm"
            variant="ghost"
            className="h-6 gap-1 px-1.5 text-[11px] text-destructive"
            disabled={tokens.length === 0}
            onClick={() => {
              onChange([])
              setSelectedIdx(null)
            }}
          >
            <Trash2 className="size-3" />
            清空
          </Button>
        </div>
      </div>

      {/* 步骤胶囊流 */}
      <div className="flex min-h-[44px] flex-wrap items-center gap-1.5 rounded-lg border bg-background p-2">
        {tokens.length === 0 ? (
          <span className="text-xs text-muted-foreground">点击下方按键添加步骤（支持点击选中定点插入与删除）</span>
        ) : (
          tokens.map((tok, idx) => {
            const active = validSel === idx
            const muted = disabledTokens?.has(tok) ?? false
            return (
              <div
                key={`${idx}-${tok}`}
                onClick={() => setSelectedIdx(active ? null : idx)}
                title={muted ? '该技能已在上方取消勾选，运行时将自动跳过' : undefined}
                className={`group inline-flex cursor-pointer items-center gap-1 rounded-md border px-2 py-1 text-xs font-medium transition ${tokenTone(tok)} ${
                  active ? 'ring-2 ring-primary ring-offset-1 ring-offset-background' : 'hover:brightness-95'
                } ${muted ? 'line-through opacity-40' : ''}`}
              >
                <span className="font-mono text-[10px] opacity-60">{idx + 1}</span>
                <span>{formatToken(tok)}</span>
                <button
                  type="button"
                  aria-label={`删除第 ${idx + 1} 步`}
                  onClick={(e) => {
                    e.stopPropagation()
                    removeAt(idx)
                  }}
                  className="ml-0.5 rounded p-0.5 opacity-60 hover:bg-destructive/15 hover:text-destructive hover:opacity-100"
                >
                  <X className="size-2.5" />
                </button>
              </div>
            )
          })
        )}
      </div>

      {/* 按键面板 + 自定义延迟 */}
      <div className="flex flex-wrap items-center gap-1.5">
        {palette.map((item) => (
          <Button
            key={item.token}
            size="sm"
            variant="outline"
            className="h-7 px-2.5 text-xs"
            disabled={tokens.length >= maxLen}
            onClick={() => insertToken(item.token)}
          >
            {item.label}
          </Button>
        ))}
        <div className="ml-auto flex items-center gap-1 rounded-md border bg-background px-1.5 py-0.5">
          <span className="text-[11px] text-muted-foreground">延迟</span>
          <Input
            type="number"
            min={0.05}
            max={10}
            step={0.1}
            value={customWait}
            onChange={(e) => setCustomWait(e.target.value)}
            className="h-6 w-14 border-0 px-1 text-xs shadow-none focus-visible:ring-0"
          />
          <span className="text-[11px] text-muted-foreground">秒</span>
          <Button
            size="sm"
            variant="secondary"
            className="h-6 px-2 text-[11px]"
            disabled={tokens.length >= maxLen}
            onClick={insertCustomWait}
          >
            插入
          </Button>
        </div>
      </div>
    </div>
  )
}

export function RotationEditorModal({
  open,
  profile,
  onClose,
  onApply,
}: {
  open: boolean
  profile: FarmProfile
  onClose: () => void
  onApply: (next: FarmProfile) => void
}) {
  const buildInitialLocal = (src: FarmProfile): FarmProfile => {
    const saved = src.smart_mash === undefined ? loadSavedRotationPrefs() : {}
    const merged: FarmProfile = { ...src, ...saved }
    const initChars = merged.smart_mash_chars?.length ? [...merged.smart_mash_chars] : [1]
    const initMain = initChars.includes(merged.smart_mash_main_char ?? 1)
      ? (merged.smart_mash_main_char ?? 1)
      : initChars[0]
    return {
      ...merged,
      purpose: 'shiny',
      smart_mash: merged.smart_mash ?? true,
      actions: [...(merged.actions ?? [])],
      refresh_keys: ['1', '2', '3'],
      scan_switch_enabled: merged.scan_switch_enabled ?? true,
      use_q: merged.use_q ?? true,
      use_e: merged.use_e ?? true,
      use_r: merged.use_r ?? true,
      smart_mash_chars: initChars,
      smart_mash_main_char: initMain,
      smart_mash_main_s: merged.smart_mash_main_s ?? 24,
      smart_mash_sub_s: merged.smart_mash_sub_s ?? 6,
      smart_mash_combo_char: merged.smart_mash_combo_char ?? 1,
      smart_mash_combo: [...(merged.smart_mash_combo ?? ['lmb_hold', 'wait05', 'lmb', 'lmb', 'lmb', 'lmb', 'lmb'])],
      smart_mash_r_after_s: merged.smart_mash_r_after_s ?? 3.0,
      smart_mash_e_after_s: merged.smart_mash_e_after_s ?? 1.5,
      step_interval_ms: merged.step_interval_ms ?? 140,
      lmb_hold_s: merged.lmb_hold_s ?? 0.65,
      ranged_pull_char: merged.ranged_pull_char ?? 1,
      ranged_pull_next_char: merged.ranged_pull_next_char ?? 0,
      death_retry_count: Math.max(0, Math.min(2, Number(merged.death_retry_count ?? 0) || 0)),
      auto_f_break: merged.auto_f_break ?? true,
      auto_ult_switch: merged.auto_ult_switch ?? false,
      low_hp_switch: merged.low_hp_switch ?? true,
    }
  }

  const [local, setLocal] = useState<FarmProfile>(() => buildInitialLocal(profile))

  useEffect(() => {
    if (open) setLocal(buildInitialLocal(profile))
  }, [open, profile])

  if (!open) return null

  const mode = local.smart_mash ? 'smart' : 'manual'
  const smartChars = local.smart_mash_chars?.length ? local.smart_mash_chars : [1, 2, 3]
  const singleCharMode = smartChars.length <= 1
  const useQ = local.use_q !== false
  const useE = local.use_e !== false
  const useR = local.use_r !== false
  const scanSwitchOn = local.scan_switch_enabled !== false
  const disabledManualTokens = new Set<string>([
    ...(!useQ ? ['q'] : []),
    ...(!useE ? ['e'] : []),
    ...(!useR ? ['r'] : []),
  ])
  const autoUltDisabled = !useR || (mode === 'smart' && singleCharMode)

  return (
    <div className="fixed inset-0 z-[1200] flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]">
      <div className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border bg-background shadow-2xl">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-3 sm:px-5 sm:py-3.5">
          <div className="flex items-center gap-2.5">
            <Sparkles className="size-4 text-primary" />
            <div>
              <h2 className="text-sm font-semibold text-foreground">战斗排轴与技能配置</h2>
              <p className="text-[11px] text-muted-foreground">应用后将自动保存至当前刷闪线路</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Segmented
              aria-label="排轴模式"
              className="[&_button]:h-7 [&_button]:px-3 [&_button]:text-xs"
              value={mode}
              options={[
                { value: 'manual', label: '普通排轴' },
                { value: 'smart', label: '智能滚键盘' },
              ]}
              onValueChange={(v) => setLocal((prev) => ({ ...prev, smart_mash: v === 'smart' }))}
            />
            <Button size="icon-sm" variant="ghost" onClick={onClose} aria-label="关闭">
              <X className="size-4" />
            </Button>
          </div>
        </div>

        {/* Scrollable Body */}
        <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
          {/* 技能启用开关（普通排轴 & 智能滚键盘通用） */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border bg-muted/20 px-3 py-2 text-xs">
            <div className="flex flex-wrap items-center gap-3">
              <span className="font-medium text-foreground">启用技能</span>
              {(
                [
                  { key: 'use_q', label: 'Q 技能', checked: useQ },
                  { key: 'use_e', label: 'E 技能', checked: useE },
                  { key: 'use_r', label: 'R 大招', checked: useR },
                ] as const
              ).map(({ key, label, checked }) => (
                <label
                  key={key}
                  className={`inline-flex cursor-pointer items-center gap-1.5 rounded-md border px-2 py-0.5 transition ${
                    checked ? 'border-primary/50 bg-primary/10 text-foreground' : 'bg-background text-muted-foreground'
                  }`}
                >
                  <input
                    type="checkbox"
                    className="size-3 accent-primary"
                    checked={checked}
                    onChange={(e) => setLocal((prev) => ({ ...prev, [key]: e.target.checked }))}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </div>
            <span className="text-[11px] text-muted-foreground">
              {!useQ && !useE && !useR
                ? '已关闭 Q/E/R：仅使用平A / 重击输出'
                : mode === 'manual'
                  ? '取消勾选的技能在执行排轴时将自动跳过'
                  : '取消勾选的技能不会自动释放'}
            </span>
          </div>

          {mode === 'manual' ? (
            <SequenceEditor
              title="普通排轴序列"
              hint="按顺序循环执行；点击步骤可选中插点，点 × 删除"
              tokens={local.actions}
              maxLen={48}
              palette={FULL_PALETTE}
              disabledTokens={disabledManualTokens}
              onChange={(next) => setLocal((prev) => ({ ...prev, actions: next }))}
            />
          ) : (
            <div className="space-y-3">
              {/* 智能滚键盘：站场输出角色与轮切时长 */}
              <div className="flex flex-wrap items-start gap-x-5 gap-y-3 rounded-xl border bg-muted/20 p-3">
                <div className="min-w-0 space-y-1.5">
                  <div className="text-[11px] font-medium text-muted-foreground">站场输出角色（可单选）</div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {[1, 2, 3].map((slot) => {
                      const checked = smartChars.includes(slot)
                      return (
                        <label
                          key={slot}
                          className={`inline-flex shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded-md border px-2 py-1 text-xs transition ${
                            checked ? 'border-primary/50 bg-primary/10 text-foreground' : 'bg-background text-muted-foreground'
                          }`}
                        >
                          <input
                            type="checkbox"
                            className="size-3 shrink-0 accent-primary"
                            checked={checked}
                            onChange={(e) => {
                              const next = e.target.checked
                                ? [...new Set([...smartChars, slot])].sort((a, b) => a - b)
                                : smartChars.filter((x) => x !== slot)
                              const safeNext = next.length ? next : [slot]
                              setLocal((prev) => ({
                                ...prev,
                                smart_mash_chars: safeNext,
                                smart_mash_main_char: safeNext.includes(prev.smart_mash_main_char ?? 1)
                                  ? prev.smart_mash_main_char
                                  : safeNext[0],
                              }))
                            }}
                          />
                          <span>{slot}号</span>
                        </label>
                      )
                    })}
                  </div>
                </div>
                <div className={`min-w-0 space-y-1.5 transition-opacity ${singleCharMode ? 'opacity-45' : ''}`}>
                  <div className="text-[11px] font-medium text-muted-foreground">
                    主C角色 / 站场时长{singleCharMode ? '（单人模式不生效）' : ''}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <select
                      aria-label="主C角色"
                      disabled={singleCharMode}
                      value={smartChars.includes(local.smart_mash_main_char ?? 1) ? (local.smart_mash_main_char ?? 1) : smartChars[0]}
                      onChange={(e) => setLocal((prev) => ({ ...prev, smart_mash_main_char: Number(e.target.value) || smartChars[0] }))}
                      className="h-7 shrink-0 rounded-md border bg-background px-2 text-xs text-foreground disabled:cursor-not-allowed"
                    >
                      {smartChars.map((slot) => (
                        <option key={slot} value={slot}>
                          {slot}号位主C
                        </option>
                      ))}
                    </select>
                    <Input
                      type="number"
                      min={2}
                      max={180}
                      step={1}
                      disabled={singleCharMode}
                      value={local.smart_mash_main_s ?? 24}
                      onChange={(e) => setLocal((prev) => ({ ...prev, smart_mash_main_s: Math.max(2, Number(e.target.value) || 24) }))}
                      className="h-7 w-16 shrink-0 text-xs"
                    />
                    <span className="shrink-0 whitespace-nowrap text-xs text-muted-foreground">秒</span>
                  </div>
                </div>
                <div className={`min-w-0 space-y-1.5 transition-opacity ${singleCharMode ? 'opacity-45' : ''}`}>
                  <div className="text-[11px] font-medium text-muted-foreground">
                    其他角色站场时长{singleCharMode ? '（单人模式不生效）' : ''}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Input
                      type="number"
                      min={1}
                      max={120}
                      step={1}
                      disabled={singleCharMode}
                      value={local.smart_mash_sub_s ?? 6}
                      onChange={(e) => setLocal((prev) => ({ ...prev, smart_mash_sub_s: Math.max(1, Number(e.target.value) || 6) }))}
                      className="h-7 w-20 shrink-0 text-xs"
                    />
                    <span className="shrink-0 whitespace-nowrap text-xs text-muted-foreground">秒</span>
                  </div>
                </div>
              </div>

              {/* 技能后摇设置：随 E / R 启用状态自动联动失效 */}
              <div className={`flex flex-wrap items-center gap-x-5 gap-y-2 rounded-xl border bg-muted/20 px-3 py-2.5 text-xs transition-opacity ${!useR && !useE ? 'opacity-45' : ''}`}>
                <label className={`inline-flex items-center gap-1.5 ${!useR ? 'opacity-45' : ''}`}>
                  <span className="font-medium text-foreground">R 大招后摇</span>
                  <Input
                    type="number"
                    min={0}
                    max={10}
                    step={0.1}
                    disabled={!useR}
                    value={local.smart_mash_r_after_s ?? 4.5}
                    onChange={(e) =>
                      setLocal((prev) => ({ ...prev, smart_mash_r_after_s: Math.max(0, Math.min(10, Number(e.target.value) || 0)) }))
                    }
                    className="h-7 w-16 text-xs"
                  />
                  <span className="text-muted-foreground">秒</span>
                </label>
                <label className={`inline-flex items-center gap-1.5 ${!useE ? 'opacity-45' : ''}`}>
                  <span className="font-medium text-foreground">E 技能后摇</span>
                  <Input
                    type="number"
                    min={0}
                    max={10}
                    step={0.1}
                    disabled={!useE}
                    value={local.smart_mash_e_after_s ?? 2.5}
                    onChange={(e) =>
                      setLocal((prev) => ({ ...prev, smart_mash_e_after_s: Math.max(0, Math.min(10, Number(e.target.value) || 0)) }))
                    }
                    className="h-7 w-16 text-xs"
                  />
                  <span className="text-muted-foreground">秒</span>
                </label>
                <span className="text-[11px] text-muted-foreground">
                  {!useR && !useE
                    ? '已取消勾选 E 与 R，无需配置技能后摇（下方短轴直接生效）'
                    : 'Q 无后摇不打断平A；仅对已勾选启用的 R / E 生效'}
                </span>
              </div>

              {/* 单角色 CD 填充短轴（与普通轴完全同款的可视化编辑器） */}
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-medium text-foreground">
                    {!useR && !useE ? '单角色平A / 重击输出短轴' : '技能 CD 期间单角色短轴（平A / 重击 / 延迟）'}
                  </span>
                  <select
                    aria-label="CD填充短轴生效角色"
                    value={local.smart_mash_combo_char ?? 0}
                    onChange={(e) => {
                      const v = Number(e.target.value) || 0
                      setLocal((prev) => ({ ...prev, smart_mash_combo_char: v }))
                    }}
                    className="h-7 rounded-md border bg-background px-2 text-xs text-foreground"
                  >
                    <option value={0}>不启用（全员纯平A）</option>
                    <option value={1}>仅 1号位 生效</option>
                    <option value={2}>仅 2号位 生效</option>
                    <option value={3}>仅 3号位 生效</option>
                  </select>
                </div>
                {(local.smart_mash_combo_char ?? 0) > 0 && (
                  <SequenceEditor
                    title={`${local.smart_mash_combo_char}号位 平A / 重击短轴`}
                    hint={!useR && !useE ? '无技能后摇等待，全程按此短轴循环输出' : 'R/E 后摇结束后从第 1 步开始循环，Q 不打断'}
                    tokens={local.smart_mash_combo ?? []}
                    maxLen={24}
                    palette={FILLER_PALETTE}
                    onChange={(next) => setLocal((prev) => ({ ...prev, smart_mash_combo: next }))}
                  />
                )}
              </div>
            </div>
          )}

          {/* 通用战斗设置（普通排轴 & 智能滚键盘共用） */}
          <div className="space-y-3 rounded-xl border bg-muted/15 p-3">
            <div className="text-xs font-semibold text-foreground">通用战斗与扫闪设置</div>

            {/* 开关行 */}
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
              <label
                className="inline-flex cursor-pointer items-center gap-2 text-xs text-foreground"
                title="赶路/巡逻时自动按 1→2→3 切人刷新 35m 探测范围，与战斗输出角色选择互不冲突"
              >
                <input
                  type="checkbox"
                  className="size-3.5 accent-amber-500"
                  checked={scanSwitchOn}
                  onChange={(e) => setLocal((prev) => ({ ...prev, scan_switch_enabled: e.target.checked }))}
                />
                <span>切人扫描特殊奇波（默认 1/2/3 轮切，不影响战斗角色）</span>
              </label>
              <label className={`inline-flex items-center gap-2 text-xs text-foreground ${autoUltDisabled ? 'cursor-not-allowed opacity-45' : 'cursor-pointer'}`}>
                <input
                  type="checkbox"
                  className="size-3.5 accent-amber-500"
                  disabled={autoUltDisabled}
                  checked={!autoUltDisabled && Boolean(local.auto_ult_switch)}
                  onChange={(e) => setLocal((prev) => ({ ...prev, auto_ult_switch: e.target.checked }))}
                />
                <span>后台大招满自动切人释放</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  className="size-3.5 accent-emerald-500"
                  checked={Boolean(local.low_hp_switch)}
                  onChange={(e) => setLocal((prev) => ({ ...prev, low_hp_switch: e.target.checked }))}
                />
                <span>低血量自动切人保命（&lt;35%）</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  className="size-3.5 accent-sky-500"
                  checked={local.auto_f_break ?? true}
                  onChange={(e) => setLocal((prev) => ({ ...prev, auto_f_break: e.target.checked }))}
                />
                <span>有「F 星鸣合击」时自动插队按 F</span>
              </label>
            </div>

            {/* 基础间隔 + 远程拉怪 */}
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-t pt-2.5 text-xs">
              <label className="inline-flex items-center gap-1.5">
                <span className="text-muted-foreground">全键默认最小间隔</span>
                <Input
                  type="number"
                  min={40}
                  max={1000}
                  step={10}
                  value={local.step_interval_ms ?? 140}
                  onChange={(e) =>
                    setLocal((prev) => ({
                      ...prev,
                      step_interval_ms: Math.max(40, Math.min(1000, Math.round(Number(e.target.value) || 140))),
                    }))
                  }
                  className="h-7 w-16 text-xs"
                />
                <span className="text-muted-foreground">ms</span>
              </label>
              <label className="inline-flex items-center gap-1.5">
                <span className="text-muted-foreground">重击长按时长</span>
                <Input
                  type="number"
                  min={0.15}
                  max={3}
                  step={0.05}
                  value={local.lmb_hold_s ?? 0.65}
                  onChange={(e) =>
                    setLocal((prev) => ({
                      ...prev,
                      lmb_hold_s: Math.max(0.15, Math.min(3, Number(e.target.value) || 0.65)),
                    }))
                  }
                  className="h-7 w-16 text-xs"
                />
                <span className="text-muted-foreground">秒</span>
              </label>
              <label className="inline-flex items-center gap-1.5">
                <span className="text-muted-foreground">远程拉怪角色</span>
                <select
                  aria-label="远程拉怪角色"
                  value={local.ranged_pull_char ?? 0}
                  onChange={(e) => setLocal((prev) => ({ ...prev, ranged_pull_char: Number(e.target.value) || 0 }))}
                  className="h-7 rounded-md border bg-background px-2 text-xs text-foreground"
                >
                  <option value={0}>不指定</option>
                  <option value={1}>1号位远程拉怪</option>
                  <option value={2}>2号位远程拉怪</option>
                  <option value={3}>3号位远程拉怪</option>
                </select>
              </label>
              {(local.ranged_pull_char ?? 0) > 0 && (
                <label className="inline-flex items-center gap-1.5">
                  <span className="text-muted-foreground">拉怪后优先切</span>
                  <select
                    aria-label="拉怪后优先切换角色"
                    value={local.ranged_pull_next_char ?? 0}
                    onChange={(e) => setLocal((prev) => ({ ...prev, ranged_pull_next_char: Number(e.target.value) || 0 }))}
                    className="h-7 rounded-md border bg-background px-2 text-xs text-foreground"
                  >
                    <option value={0}>不切换（直接开打）</option>
                    <option value={1}>切 1号位</option>
                    <option value={2}>切 2号位</option>
                    <option value={3}>切 3号位</option>
                  </select>
                </label>
              )}
              <label
                className="inline-flex items-center gap-1.5"
                title="非全员阵亡时自动打开大地图传送至最近星脉节点/简易星脉满血后重试当前线路；全员阵亡始终自动等待并点击「复苏」兜底重试"
              >
                <span className="text-muted-foreground">阵亡重试</span>
                <select
                  aria-label="角色阵亡重试"
                  value={local.death_retry_count ?? 0}
                  onChange={(e) =>
                    setLocal((prev) => ({
                      ...prev,
                      death_retry_count: Math.max(0, Math.min(2, Number(e.target.value) || 0)),
                    }))
                  }
                  className="h-7 rounded-md border bg-background px-2 text-xs text-foreground"
                >
                  <option value={0}>关闭（仅全灭复苏）</option>
                  <option value={1}>阵亡 1 人重试</option>
                  <option value={2}>阵亡 2 人重试</option>
                </select>
              </label>
            </div>
            {(local.ranged_pull_char ?? 0) > 0 &&
              (local.ranged_pull_next_char ?? 0) === (local.ranged_pull_char ?? 0) &&
              (local.smart_mash_main_char ?? 1) !== (local.ranged_pull_next_char ?? 0) && (
                <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-500/35 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-800 dark:text-amber-200">
                  <span>
                    提示：「拉怪后优先切」与远程拉怪角色同为 {local.ranged_pull_char}号位，拉到怪后会先在 {local.ranged_pull_char}号位站满副槽时长再轮切；若想拉到怪立刻切主C，建议改为 {local.smart_mash_main_char ?? 1}号位。
                  </span>
                  <button
                    type="button"
                    className="shrink-0 rounded border border-amber-500/50 bg-background/80 px-2 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-500/20 dark:text-amber-100"
                    onClick={() =>
                      setLocal((prev) => ({
                        ...prev,
                        ranged_pull_next_char: prev.smart_mash_main_char ?? 1,
                      }))
                    }
                  >
                    改为切 {local.smart_mash_main_char ?? 1}号位主C
                  </button>
                </div>
              )}

            {/* 定时切人扫描兜底（遇闪停机及 3D 浮标识别档位统一在巡航页底部控制） */}
            <div className={`flex flex-wrap items-center justify-between gap-2 border-t pt-2.5 text-xs transition-opacity ${!scanSwitchOn ? 'opacity-45' : ''}`}>
              <span className="text-[11px] text-muted-foreground">
                定时切人扫描兜底（0=关，遇闪停机与 3D 浮标识别档位请在巡航页底部设置）
              </span>
              <div className="flex items-center gap-1.5">
                <Input
                  type="number"
                  min={0}
                  max={120}
                  step={1}
                  disabled={!scanSwitchOn}
                  className="h-7 w-16 text-xs"
                  value={local.refresh_interval_s}
                  onChange={(e) =>
                    setLocal((prev) => ({ ...prev, refresh_interval_s: Math.max(0, Math.min(120, Number(e.target.value) || 0)) }))
                  }
                />
                <span className="text-xs text-muted-foreground">秒</span>
              </div>
            </div>
          </div>
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t px-4 py-3 sm:px-5">
          <Button
            size="sm"
            variant="ghost"
            className="gap-1.5 text-xs text-muted-foreground"
            onClick={() =>
              setLocal((prev) => ({
                ...prev,
                actions: [...profile.actions],
                scan_switch_enabled: profile.scan_switch_enabled ?? true,
                use_q: profile.use_q ?? true,
                use_e: profile.use_e ?? true,
                use_r: profile.use_r ?? true,
                smart_mash: profile.smart_mash,
                smart_mash_chars: profile.smart_mash_chars?.length ? [...profile.smart_mash_chars] : [1, 2, 3],
                smart_mash_combo: [...(profile.smart_mash_combo ?? [])],
                smart_mash_r_after_s: profile.smart_mash_r_after_s ?? 4.5,
                smart_mash_e_after_s: profile.smart_mash_e_after_s ?? 2.5,
                death_retry_count: Math.max(0, Math.min(2, Number(profile.death_retry_count ?? 0) || 0)),
              }))
            }
          >
            <RotateCcw className="size-3.5" />
            还原修改
          </Button>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="outline" onClick={onClose}>
              取消
            </Button>
            <Button
              size="sm"
              onClick={() => {
                onApply({
                  ...local,
                  purpose: 'shiny',
                  refresh_keys: ['1', '2', '3'],
                  auto_ult_switch: autoUltDisabled ? false : Boolean(local.auto_ult_switch),
                })
                onClose()
              }}
            >
              应用并保存
            </Button>
          </div>
        </div>
      </div>
    </div>
  )
}
