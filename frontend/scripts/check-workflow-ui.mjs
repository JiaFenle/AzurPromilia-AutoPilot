import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { createRequire } from 'node:module'
const require = createRequire(import.meta.url)
const { JSDOM } = require('jsdom')
const { window } = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' })
const { document } = window
Object.assign(globalThis, {
  window,
  document: window.document,
  localStorage: window.localStorage,
  FormData: window.FormData,
  requestAnimationFrame: (fn) => setTimeout(fn, 0),
  IS_REACT_ACT_ENVIRONMENT: true,
})
window.HTMLElement.prototype.scrollIntoView = () => {}
const { createElement, act } = require('react')
const { createRoot } = require('react-dom/client')
const { outputFiles } = await build({
  entryPoints: ['src/features/workflow/WorkflowPage.tsx'],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'cjs',
  jsx: 'automatic',
  packages: 'external',
  loader: { '.css': 'empty' },
  plugins: [
    {
      name: 'fixture',
      setup(b) {
        b.onResolve(
          { filter: /queries$|stores\/(ui|engine)$|useProcesses$|dialogs$|^@tanstack\/react-query$/ },
          () => ({ path: 'fixture', namespace: 'mock' }),
        )
        b.onLoad({ filter: /.*/, namespace: 'mock' }, () => ({
          contents: `
      export const useUi=f=>f({mapId:'m'})
      useUi.getState=()=>({setPage:async()=>{}})
      export const useEngine=f=>f({connected:true,snapshot:{phase:'待机',info:{}}})
      useEngine.getState=()=>({connected:true})
      export const useHealth=()=>({}),useConfigSchema=()=>({}),usePerceptionModels=()=>({})
      export const useMaps=()=>({data:[{id:'m',name:'测试地图'}]})
      export const useRoutes=()=>({data:{route_store:{routes:[{id:'r',name:'测试线路'}]}}})
      export const useQueryClient=()=>({getMutationCache:()=>({subscribe:f=>{globalThis.stopEngine=()=>f({type:'updated',action:{type:'pending'},mutation:{options:{mutationKey:['engine-command']},state:{variables:'stop'}}});return ()=>{}}}),isMutating:()=>0})
      export const useProcesses=()=>({engine:{health:async()=>({native_window:true,simulate:false,readonly:false}),snapshot:async()=>({}),shutdown:async()=>{globalThis.testPower=true}},gathering:{read:async()=>({summary:{total_actions:4,total_items:6,unique_items:2}})}})
      export const confirmAction=async()=>globalThis.accept!==false
    `,
        }))
      },
    },
  ],
})
const mod = { exports: {} }
Function('module', 'require', outputFiles[0].text)(mod, require)
let root,
  active = false
async function mount() {
  root = createRoot(document.getElementById('root'))
  await act(async () =>
    root.render(
      createElement(mod.exports.default, {
        onActive: (v) => {
          active = v
        },
      }),
    ),
  )
}
const $ = (s) => document.querySelector(s)
const all = (s) => [...document.querySelectorAll(s)]
async function click(text) {
  const el = all('button').find((e) => e.title === text || e.textContent === text)
  assert(el && !el.disabled, text)
  await act(async () => el.click())
}
async function add(kind) {
  if (!$('.wf-picker')) await click('添加任务')
  await act(async () =>
    all('.wf-grid button')
      .find((e) => e.querySelector('span').textContent === kind)
      .click(),
  )
}
await mount()
await add('等待')
assert($('.wf-picker'))
assert.equal(all('.wf-grid button:enabled').length, 10)
assert.equal(all('.wf-grid button:disabled').length, 3)
assert.equal(all('.wf-group').length, 4)
await act(async () => $('.wf-group').click())
assert.equal(all('.wf-grid button:enabled').length, 7)
const search = $('.wf-picker input')
async function filter(text) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(search, text)
    search.dispatchEvent(new window.Event('input', { bubbles: true }))
  })
}
await filter('等待')
assert.equal(all('.wf-grid button').length, 1)
await add('等待')
assert.equal($('.wf-grid small').textContent, '2')
assert.equal(search.value, '等待')
await filter('无此任务')
assert.equal(all('.wf-grid button').length, 0)
await filter('')
await act(async () =>
  $('.wf-resize').dispatchEvent(new window.KeyboardEvent('keydown', { bubbles: true, key: 'ArrowUp' })),
)
assert.equal($('.wf-resize').getAttribute('aria-valuenow'), '53')
await click('收起任务库')
assert(!$('.wf-picker'))
await act(async () => $('.wf-summary').click())
await click('移除')
await act(async () => $('.wf-summary').click())
await click('复制')
await click('下移')
await click('移除')
await add('采集统计')
assert.equal(all('.wf-grid button:enabled small').length, 2)
await click('添加任务')
assert(!$('.wf-picker'))
await act(async () => all('.wf-summary')[1].click())
assert.equal(all('.wf-row').length, 2)
async function drag(from, to) {
  const fire = (el, type) =>
    el.dispatchEvent(
      Object.assign(new window.Event(type, { bubbles: true, cancelable: true }), { dataTransfer: { setData() {} } }),
    )
  await act(async () => fire(all('.wf-grip')[from], 'dragstart'))
  await act(async () => fire(all('.wf-row')[to], 'dragover'))
  await act(async () => fire(all('.wf-row')[to], 'drop'))
}
await drag(1, 0)
assert.equal($('.wf-summary b').textContent, '采集统计')
await click('下移')
await click('上移')
assert.equal($('.wf-summary b').textContent, '采集统计')
await click('添加任务')
await click('开始执行')
assert(!$('.wf-picker'))
assert(active)
assert.match($('.wf-log').textContent, /6 件/)
await click('停止队列')
assert(!active)
await click('开始执行')
assert(active)
await act(async () => globalThis.stopEngine())
assert(!active)
await act(async () => all('.wf-line input')[1].click())
await click('开始执行')
assert(!active)
assert.match($('.wf-log').textContent, /全部完成/)
await click('复制方案')
await click('保存名称')
assert.equal(all('.wf-tabs>div button').length, 2)
await click('定时')
assert(all('button').find((e) => e.textContent === '确认定时').disabled)
const field = $('input[type=time]')
await act(async () => {
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(field, '11:37')
  field.dispatchEvent(new window.Event('input', { bubbles: true }))
})
await click('确认定时')
assert(active)
assert.match($('.wf-body aside').textContent, /等待定时/)
await click('停止队列')
assert(!active)
await act(async () => root.unmount())
await mount()
assert.equal(all('.wf-row').length, 2)
assert.equal(all('.wf-line input')[1].checked, false)
await click('历史记录')
assert.match($('.wf-log').textContent, /队列已停止/)
await click('删除方案')
assert.equal(all('.wf-tabs>div button').length, 1)
await click('新建方案')
await click('保存名称')
await add('循环')
assert($('.wf-loop'))
if (!$('.wf-target')) await click('循环内添加任务')
await add('采集统计')
await add('采集统计')
assert.equal(all('.wf-loop-body .wf-row').length, 2)
await click('循环内 · 退出')
await add('关机')
await add('等待')
const lastPower = () => $('.wf-list>.wf-row:last-child.wf-power input[type=checkbox]')
assert(lastPower() && !lastPower().checked)
await click('添加任务')
await act(async () => $('footer input').click())
await act(async () => $('footer input').click())
assert(!lastPower().checked)
await act(async () => all('.wf-list>.wf-row>.wf-line input')[1].click())
await click('开始执行')
assert(!active)
assert.equal(all('.wf-log p').filter((el) => el.textContent.includes('6 件')).length, 4)
await act(async () => lastPower().click())
globalThis.accept = false
await click('开始执行')
assert(!active)
assert.match($('.wf-log').textContent, /已取消执行/)
globalThis.accept = true
await click('开始执行')
assert(active)
assert.match($('.wf-shutdown-note').textContent, /倒计时/)
await click('取消关机')
assert(!active)
assert(!globalThis.testPower)
await click('复制方案')
await click('保存名称')
await act(async () => root.unmount())
await mount()
assert.equal(all('.wf-loop-body .wf-row').length, 2)
assert(lastPower())
await act(async () => $('.wf-loop .wf-summary').click())
await click('解散循环')
assert.equal(all('.wf-list>.wf-row').length, 4)
await act(async () => root.unmount())
window.close()
console.log('工作流页面增删、排序、复制、执行、取消、定时校验、历史与重载通过')
