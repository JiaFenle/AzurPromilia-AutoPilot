/** 急停热键绑定：把一次按键事件转成后端 parse_hotkey 接受的写法（如 Ctrl+Shift+F12）。 */

export interface HotkeyEventLike {
  key: string
  code: string
  ctrlKey: boolean
  altKey: boolean
  shiftKey: boolean
  metaKey: boolean
}

const MODIFIER_KEYS = new Set(['Control', 'Alt', 'Shift', 'Meta', 'OS', 'AltGraph'])
const SPECIAL: Record<string, string> = {
  Pause: 'Pause',
  ScrollLock: 'ScrollLock',
  Insert: 'Insert',
  Delete: 'Delete',
  Home: 'Home',
  End: 'End',
  PageUp: 'PageUp',
  PageDown: 'PageDown',
}

export type HotkeyCapture =
  | { kind: 'pending' } // 只按了修饰键，继续等主键
  | { kind: 'cancel' }
  | { kind: 'bound'; value: string }
  | { kind: 'invalid'; reason: string }

export function captureHotkey(e: HotkeyEventLike): HotkeyCapture {
  if (MODIFIER_KEYS.has(e.key)) return { kind: 'pending' }
  const mods = [e.ctrlKey && 'Ctrl', e.altKey && 'Alt', e.shiftKey && 'Shift', e.metaKey && 'Win'].filter(
    Boolean,
  ) as string[]
  if (e.key === 'Escape' && mods.length === 0) return { kind: 'cancel' }
  let main: string | undefined
  // 按 code 取物理键：Shift+1 的 key 是 "!"，Ctrl+Pause 的 key 可能是 "Cancel"。
  if (/^F([1-9]|1\d|2[0-4])$/.test(e.code)) main = e.code
  else if (/^Key[A-Z]$/.test(e.code)) main = e.code.slice(3)
  else if (/^Digit\d$/.test(e.code)) main = e.code.slice(5)
  else if (e.code in SPECIAL) main = SPECIAL[e.code]
  if (!main) return { kind: 'invalid', reason: `不支持“${e.key}”，请用 F1–F24、Pause、Insert 等功能键` }
  if (main.length === 1 && !mods.some((m) => m !== 'Shift'))
    return { kind: 'invalid', reason: `字母/数字键必须配合 Ctrl、Alt 或 Win，否则会吞掉游戏按键` }
  return { kind: 'bound', value: [...mods, main].join('+') }
}

const GAME_KEY_CODES: Record<string, string> = {
  Space: 'space',
  ControlLeft: 'ctrl',
  ControlRight: 'ctrl',
  ShiftLeft: 'shift',
  ShiftRight: 'shift',
  AltLeft: 'alt',
  AltRight: 'alt',
  Tab: 'tab',
  CapsLock: 'caps_lock',
  Backquote: '`',
  Minus: '-',
  Equal: '=',
  BracketLeft: '[',
  BracketRight: ']',
  Backslash: '\\',
  Semicolon: ';',
  Quote: "'",
  Comma: ',',
  Period: '.',
  Slash: '/',
  Insert: 'insert',
  Delete: 'delete',
  Home: 'home',
  End: 'end',
  PageUp: 'page_up',
  PageDown: 'page_down',
}

const GAME_KEY_LABELS: Record<string, string> = {
  space: 'Space',
  ctrl: 'Ctrl',
  shift: 'Shift',
  alt: 'Alt',
  tab: 'Tab',
  caps_lock: 'CapsLock',
  insert: 'Insert',
  delete: 'Delete',
  home: 'Home',
  end: 'End',
  page_up: 'PageUp',
  page_down: 'PageDown',
  lbutton: '左键 (LMB)',
  rbutton: '右键 (RMB)',
  xbutton1: '侧键1 (X1)',
  xbutton2: '侧键2 (X2)',
}

/** 格式化游戏单键显示（如 space -> Space, ctrl -> Ctrl, m -> M, rbutton -> 右键 (RMB), xbutton1 -> 侧键1 (X1)）。 */
export function formatGameKeyLabel(raw: string): string {
  const k = String(raw ?? '').trim().toLowerCase()
  if (!k) return ''
  if (k in GAME_KEY_LABELS) return GAME_KEY_LABELS[k]
  if (/^f([1-9]|1[0-2])$/.test(k)) return k.toUpperCase()
  return k.length === 1 ? k.toUpperCase() : k
}

/** 捕获鼠标键（button 0 = 左键, button 2 = 右键, button 3 = 后退/XButton1, button 4 = 前进/XButton2）。 */
export function captureGameMouseButton(button: number): HotkeyCapture | null {
  if (button === 0) return { kind: 'bound', value: 'lbutton' }
  if (button === 2) return { kind: 'bound', value: 'rbutton' }
  if (button === 3) return { kind: 'bound', value: 'xbutton1' }
  if (button === 4) return { kind: 'bound', value: 'xbutton2' }
  return null
}

/** 游戏内单键换绑：捕获任意单个物理键（含 Space/Ctrl/Shift/Alt/Tab/字母/数字/F1-F12）；Esc 取消。 */
export function captureGameKey(e: HotkeyEventLike): HotkeyCapture {
  if (e.key === 'Escape' || e.code === 'Escape') return { kind: 'cancel' }
  if (e.code in GAME_KEY_CODES) return { kind: 'bound', value: GAME_KEY_CODES[e.code] }
  if (/^Key([A-Z])$/.test(e.code)) return { kind: 'bound', value: e.code.slice(3).toLowerCase() }
  if (/^Digit(\d)$/.test(e.code)) return { kind: 'bound', value: e.code.slice(5) }
  if (/^F([1-9]|1[0-2])$/.test(e.code)) return { kind: 'bound', value: e.code.toLowerCase() }
  return { kind: 'invalid', reason: `不支持“${e.key}”，请按字母、数字、Space、Ctrl、Shift、Alt、Tab、F1–F12 或鼠标左/右/侧键` }
}
