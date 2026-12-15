import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'
import ts from 'typescript'

const fileName = '../src/features/settings/StoragePage.tsx'
const source = await readFile(new URL(fileName, import.meta.url), 'utf8')
const output = ts.transpileModule(source, {
  fileName,
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
}).outputText

const state = []
let cursor = 0
function useState(initial) {
  const index = cursor++
  if (!(index in state)) state[index] = initial
  return [
    state[index],
    (value) => {
      state[index] = value
    },
  ]
}
const row = { size: 10, count: 1, available: 10 }
const groups = { trace: row, corridors: row, special: { ...row, available: 0, protected: true } }
const answers = []
const deletes = []
let readonly = false
const api = {
  storagePreview: async (_, categories) => ({
    token: 'preview',
    count: 1,
    size: 10,
    files: ['trace.jsonl'],
    corridors: categories.includes('corridors'),
  }),
  storageCleanup: async (...args) => {
    deletes.push(args)
    return { count: 1, size: 10, skipped: 0 }
  },
}
const jsx = (type, props) => ({ type, props })
const deps = {
  react: { useState },
  'react/jsx-runtime': { jsx, jsxs: jsx },
  '@tanstack/react-query': {
    useQuery: () => ({ data: { groups }, isFetching: false, isError: false }),
    useQueryClient: () => ({ invalidateQueries: async () => {} }),
  },
  '@/components/ui/button': { Button: 'button' },
  '@/lib/api': { api },
  '@/lib/queries': { useHealth: () => ({ data: { readonly } }) },
  '@/lib/dialogs': { confirmAction: async () => answers.shift() },
}
const component = {}
vm.runInNewContext(output, { exports: component, require: (name) => deps[name] })
function nodes(node) {
  if (Array.isArray(node)) return node.flatMap(nodes)
  return node?.props ? [node, ...nodes(node.props.children)] : []
}
function render(locked = false) {
  cursor = 0
  return nodes(component.StoragePage({ locked }))
}
const button = (name, locked) =>
  render(locked).find((node) => node.type === 'button' && node.props.children === name).props
async function click(name) {
  const action = button(name)
  assert.equal(action.disabled, false)
  action.onClick()
  await new Promise((resolve) => setImmediate(resolve))
}

assert.equal(button('确认清理').disabled, true)
assert.equal(button('选择建议清理项', true).disabled, true)
readonly = true
assert.equal(button('选择建议清理项').disabled, true)
readonly = false
await click('选择建议清理项')
const boxes = render().filter((node) => node.type === 'input')
assert.deepEqual(
  boxes.map((node) => node.props.checked),
  [false, true, false],
)
assert.equal(boxes[2].props.disabled, true)
await click('预览清理')
assert.equal(button('确认清理').disabled, false)
render()
  .find((node) => node.props['aria-label'] === '文件时间')
  .props.onChange({ target: { value: '7' } })
assert.equal(button('确认清理').disabled, true)
render()
  .find((node) => node.type === 'input')
  .props.onChange()
await click('预览清理')
answers.push(true, false)
await click('确认清理')
assert.equal(deletes.length, 0)
answers.push(true, true)
await click('确认清理')
assert.deepEqual(deletes, [['preview', true]])
assert.equal(button('确认清理').disabled, true)
console.log('存储管理：只读、任务互斥、保护项、筛选失效、走廊确认及取消通过')
