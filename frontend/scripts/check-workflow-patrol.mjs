import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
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
// Mount both real pages, isolating the game, API, and unrelated map widgets.
const { outputFiles } = await build({
  stdin: {
    resolveDir: process.cwd(),
    loader: 'tsx',
    contents: `
    import { useState } from 'react'
    import Workflow from './src/features/workflow/WorkflowPage'
    import { PatrolPanel } from './src/features/patrol/PatrolPanel'
    import { useUi } from '@/stores/ui'
    export default function Test(){
      const page=useUi(s=>s.page)
      const [active,set]=useState(false)
      return <>{page==='patrol'&&<PatrolPanel/>}
        {(active||page==='workflow')&&<div hidden={page!=='workflow'}><Workflow onActive={set}/></div>}
      </>
    }
  `,
  },
  bundle: true,
  write: false,
  platform: 'node',
  format: 'cjs',
  jsx: 'automatic',
  packages: 'external',
  loader: { '.css': 'empty' },
  plugins: [
    {
      name: 'test',
      setup(b) {
        b.onResolve({ filter: /^@\/lib\/patrol-state$/ }, () => ({ path: resolve('src/lib/patrol-state.ts') }))
        b.onResolve(
          {
            filter:
              /^@\/|queries$|stores\/(ui|engine)$|useProcesses$|dialogs$|^@tanstack\/react-query$|^\.\/(ChildSessionBar|DetectorModelSwitch|LiveStatus|LastResult|Preflight|RouteList|PatrolScheduleCard)$/,
          },
          () => ({ path: 'fixture', namespace: 'mock' }),
        )
        b.onLoad({ filter: /.*/, namespace: 'mock' }, () => ({
          resolveDir: process.cwd(),
          loader: 'tsx',
          contents: `
      import {create} from 'zustand'
      export const useUi=create(set=>({page:'workflow',mapId:'m',setPage:async page=>set({page})}))
      globalThis.navigate=useUi.getState().setPage
      export const useEngine=create(()=>({connected:true,snapshot:{phase:'待机',info:{}}}))
      const empty=()=>null, off=()=>()=>{}, query=()=>({})
      export const Panel=({children,footer})=><section id="native">{children}{footer}</section>
      export const Popover=({defaultOpen})=><span id="settings">{String(defaultOpen)}</span>
      export const PopoverContent=empty,PopoverTrigger=empty,Segmented=empty,Tip=empty,Checkbox=empty
      export const Button=({children,disabled,onClick})=><button disabled={disabled} onClick={onClick}>{children}</button>
      export const ChildSessionBar=empty,RuntimeEnvControls=empty,LastResult=empty,LiveStatus=empty,
        DetectorModelSwitch=empty,MissingResourcesNotice=empty,ModeSection=empty,PatrolScheduleCard=empty,
        ROUTE_KEY='巡航航线',RouteList=empty,confirmAction=empty,confirmAllRouteLeave=empty
      const items=Object.entries({'地图':'m','巡航航线':['r'],'运行模式':'全地图巡航','扫描方式':'航点位巡航',
        '校准策略':'大地图+小地图','巡航控制方式':'固定镜头 WASD','镜头导航方案':'全新方案 B Autopilot（实验）'
      }).map(([key,value])=>({key,value,options:[value]}))
      const schema={ready:true,readonly:false,map_id:'m',categories:[{items}]}
      export const useConfigItem=key=>items.find(i=>i.key===key),useConfigSet=query,useUiPreferencesSet=query,
        useConfigPending=empty,useMapPending=empty,useRecordedFollowPending=empty,useRecordedFollow=query,
        useConfigSchema=()=>({data:schema}),useHealth=()=>({data:{simulate:false,readonly:false}}),
        useMaps=()=>({data:[{id:'m',name:'地图'}]}),usePerceptionModels=query,useGates=()=>({data:{rows:[{ok:true}]}}),
        useRoutes=()=>({data:{ok:true,route_store:{routes:[{id:'r',name:'线路',waypoints:[]}]}}})
      export const useQueryClient=()=>({getMutationCache:()=>({subscribe:off}),getQueryCache:()=>({subscribe:off}),getQueryState:empty,isMutating:()=>0})
      export const useEngineCommand=()=>({mutateAsync:async command=>{
        globalThis.commands.push(command)
        return {ok:true,snapshot:{running:true,patrol:{active_plan:{map_id:'m',run_id:'live',route_id:'r'}}}}
      }})
      export const useProcesses=()=>({
        engine:{snapshot:async()=>({})},patrol:{lastResult:async()=>({result:{run_id:'live',finalized:true,outcome:'success',status:'成功'}})},
        gathering:{read:async()=>({summary:{total_actions:5,total_items:7,unique_items:1}})}})
    `,
        }))
      },
    },
  ],
})
const mod = { exports: {} }
Function('module', 'require', outputFiles[0].text)(mod, require)
const commands = []
globalThis.commands = commands
const root = createRoot(document.querySelector('#root'))
await act(async () => root.render(createElement(mod.exports.default)))
async function click(selector, label = '') {
  const button = [...document.querySelectorAll(selector)].find((e) => e.textContent.includes(label))
  assert(button && !button.disabled, label + ': ' + document.body.textContent.slice(-300))
  await act(async () => button.click())
}
await click('footer button', '添加任务')
await click('.wf-grid button', '巡航')
await click('.wf-grid button', '采集统计')
await click('footer button', '添加任务')
await click('.wf-summary', '巡航')
await click('.wf-patrol-links button', '去巡航设置')
assert.equal(document.querySelector('#settings').textContent, 'true')
assert.equal(commands.length, 0)
await click('#native button', '返回工作流')
assert(!document.querySelector('#native'))
await click('.wf-patrol-links button', '去选地图与线路')
assert.equal(document.querySelector('#settings').textContent, 'false')
assert.equal(commands.length, 0)
await click('#native button', '开始巡航')
assert.deepEqual(commands, ['start'])
const finish = async () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 710))
  })
await finish()
assert(!document.querySelector('#native'))
assert(!document.querySelector('.wf-log').textContent.includes('7 件'))
await click('footer button', '开始执行')
assert(document.querySelector('#native'))
assert.deepEqual(commands, ['start', 'start'])
await finish()
assert(!document.querySelector('#native'))
assert.match(document.querySelector('.wf-log').textContent, /7 件/)

await click('.wf-summary', '巡航')
const choose = async (index, value) =>
  act(async () => {
    const field = document.querySelectorAll('.wf-fields select')[index]
    field.value = value
    field.dispatchEvent(new window.Event('change', { bubbles: true }))
  })
await choose(0, 'confirm')
await choose(1, 'force')
await click('footer button', '开始执行')
assert.equal(commands.length, 2)
await click('#native button', '开始强制循环')
assert.deepEqual(commands[2], { action: 'start', forced_rounds: 1 })
await finish()
assert.match(document.querySelector('.wf-log').textContent, /7 件/)
await click('.wf-summary', '巡航')
await choose(0, 'auto')
await choose(1, 'current')
await click('.wf-actions button', '复制')
await click('footer button', '开始执行')
await finish()
assert.equal(commands.length, 5)
await finish()
assert.match(document.querySelector('.wf-log').textContent, /全部完成/)
await act(async () => globalThis.navigate('patrol'))
assert(!document.querySelector('#native').textContent.includes('返回工作流'))
assert.equal(commands.length, 5)
await click('#native button', '开始巡航')
assert.equal(commands.length, 6)
assert(document.querySelector('#native'))
await act(async () => root.unmount())
window.close()
console.log('原巡航页面跳转、配置不启动、手动开始、自动开始、完成返回并继续下一项通过')
