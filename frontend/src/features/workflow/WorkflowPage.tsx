import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { PanelRight, ChevronsUpDown, Clock3, Copy, ListOrdered, Pencil, Play, Plus, Square, Trash2 } from 'lucide-react'
import { confirmAction } from '../../lib/dialogs'
import { useConfigSchema, useHealth, useMaps, usePerceptionModels, useRoutes } from '../../lib/queries'
import type { RouteStoreResponse } from '../../lib/types'
import { useUi } from '../../stores/ui'
import { useEngine } from '../../stores/engine'
import { flushSync } from 'react-dom'
import { visitPatrol } from './patrolPage'
import { executor, selection, setting, busy } from './execute'
import {
  copyStep,
  flatten,
  insert,
  id,
  names,
  sequence,
  sleep,
  step,
  valid,
  type Kind,
  type Plan,
  type Step,
} from './queue'
import { useProcesses } from './useProcesses'
import { Rows, Picker } from './Rows'
import './workflow.css'

const key = 'apap.workflow.v1'
const historyKey = key + '.history'
const fresh = (name: string): Plan => ({ id: id(), name, steps: [] })
function initial() {
  try {
    const data = JSON.parse(localStorage.getItem(key) ?? 'null')
    if (valid(data?.plans)) return { plans: data.plans, selected: String(data.selected), error: '' }
    if (data !== null) throw Error()
  } catch {
    return { plans: [fresh('我的方案')], selected: '', error: '无法读取本地方案，已暂停自动保存' }
  }
  return { plans: [fresh('我的方案')], selected: '', error: '' }
}
function history(): string[] {
  try {
    const data = JSON.parse(localStorage.getItem(historyKey) ?? '[]')
    if (Array.isArray(data)) return data.filter((s) => typeof s === 'string').slice(0, 40)
  } catch {
    /* 历史不可用时仍可编辑方案。 */
  }
  return []
}
const clock = () => new Date().toLocaleTimeString('zh-CN', { hour12: false })
const empty = { row: '', done: 0, total: 0, status: '待执行' }
export default function WorkflowPage({ onActive }: { onActive: (value: boolean) => void }) {
  const [saved] = useState(initial)
  const [plans, setPlans] = useState<Plan[]>(saved.plans)
  const [selected, select] = useState(saved.selected)
  const plan = plans.find((p) => p.id === selected) ?? plans[0]
  const [warning, warn] = useState(saved.error)
  const [open, setOpen] = useState<string[]>([])
  const [compactInfo, setCompactInfo] = useState(false)
  const [picker, setPicker] = useState(false)
  const [inside, setInside] = useState('')
  function pick(value: boolean, target = '') {
    setPicker(value)
    setInside(target)
  }
  const [editing, edit] = useState(false)
  const [time, setTime] = useState('')
  const [timer, setTimer] = useState(false)
  const [progress, show] = useState(empty)
  const [log, setLog] = useState<string[]>([])
  const [past, setPast] = useState(history)
  const [showPast, viewPast] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const [active, lock] = useState(false)
  const [committing, setCommitting] = useState(false)
  const [roundLabel, setRoundLabel] = useState('')
  const p = useProcesses()
  const qc = useQueryClient()
  const maps = useMaps().data ?? []
  const config = useConfigSchema().data
  const health = useHealth().data
  usePerceptionModels()
  const mapId = useUi((s) => s.mapId)
  const mid = config?.map_id || mapId
  const routes = useRoutes(mid).data?.route_store?.routes ?? []
  const routeNames = new Map(routes.map((r) => [mid + '/' + r.id, r.name]))
  const ids = config ? selection(config) : []
  const snapshot = useEngine((s) => s.snapshot)
  const connected = useEngine((s) => s.connected)
  const enabled = plan.steps.filter((s) => s.enabled)
  const rows = flatten(plan.steps)
  const selectable = rows.filter((s) => s.kind !== 'shutdown')
  const all = selectable.length > 0 && selectable.every((s) => s.enabled)
  const chosen = enabled.reduce((n, row) => n + (row.body ? row.body.filter((c) => c.enabled).length : 1), 0)
  const power = enabled.find((s) => s.kind === 'shutdown')
  const target = plan.steps.some((s) => s.id === inside && s.body) ? inside : ''
  const expanded = !!rows.length && rows.every((s) => open.includes(s.id))
  const current = rows.find((s) => s.id === progress.row)
  const lines = showPast ? past : log
  useEffect(() => {
    if (saved.error) return
    try {
      localStorage.setItem(key, JSON.stringify({ plans, selected: plan.id }))
    } catch {
      warn('本地保存失败，请检查存储空间')
    }
  }, [plans, plan.id, saved.error])
  useEffect(
    () => () => {
      controller.current?.abort()
    },
    [],
  )
  function choose(next: Plan) {
    pick(false)
    select(next.id)
    setOpen([])
    edit(false)
    setTimer(false)
    setTime('')
    show(empty)
    setLog([])
    viewPast(false)
  }
  function update(change: Partial<Plan>) {
    setPlans(plans.map((item) => (item === plan ? { ...item, ...change } : item)))
  }
  function create(copy = false) {
    const next = fresh(copy ? plan.name + ' 副本' : '方案 ' + (plans.length + 1))
    if (copy) next.steps = plan.steps.map(copyStep)
    setPlans([...plans, next])
    choose(next)
    edit(true)
  }
  async function remove() {
    if (!(await confirmAction('删除「' + plan.name + '」及其中的所有任务？', { confirmText: '删除' }))) return
    const left = plans.filter((item) => item !== plan)
    if (!left.length) left.push(fresh('我的方案'))
    setPlans(left)
    choose(left[0])
  }
  function add(kind: Kind) {
    const row = step(
      kind,
      kind === 'patrol' || (kind === 'egg' && !['felis', 'sprout_valley'].includes(mid)) ? '' : mid,
      kind === 'check' ? (ids[0] ?? routes[0]?.id ?? '') : '',
    )
    update({ steps: insert(plan.steps, row, kind === 'shutdown' ? '' : target) })
    if (kind === 'shutdown') setInside('')
    if (kind === 'loop') setInside(row.id)
    if (kind === 'loop' || kind === 'shutdown') setOpen([...open, row.id])
    show(empty)
    requestAnimationFrame(() =>
      document.getElementById('workflow-step-' + row.id)?.scrollIntoView({ block: 'nearest' }),
    )
  }
  function message(text: string) {
    const line = clock() + '  ' + text
    setLog((prev) => [line, ...prev].slice(0, 120))
  }
  async function run(configure?: Step, settings = false) {
    if (controller.current || (!configure && !enabled.length)) return
    pick(false)
    setCompactInfo(false)
    const ctl = new AbortController()
    controller.current = ctl
    lock(true)
    flushSync(() => onActive(true))
    setLog([])
    viewPast(false)
    edit(false)
    if (!configure) setOpen([])
    const unsubscribe = qc.getMutationCache().subscribe((event) => {
      if (
        event.type === 'updated' &&
        event.action.type === 'pending' &&
        event.mutation.options.mutationKey?.[0] === 'engine-command' &&
        event.mutation.state.variables === 'stop'
      )
        ctl.abort()
    })
    let status = '',
      reason = ''
    const ready = () =>
      useEngine.getState().connected &&
      ![
        'config-write',
        'route-write',
        'map-management',
        'engine-command',
        'recording-command',
        'egg-thief-preview',
      ].some((k) => qc.isMutating({ mutationKey: [k] }))
    const cached = (map: string, rid: string) =>
      qc.getQueryData<RouteStoreResponse>(['routes', map])?.route_store?.routes.find((r) => r.id === rid)
    try {
      show({ ...empty, status: '准备执行' })
      if (!configure && power) {
        if (enabled.length === 1) throw Error('关机前请至少启用一项任务')
        const state = await p.engine.health()
        if (!state.native_window || state.simulate !== false || state.readonly !== false)
          throw Error('关机仅支持本机桌面端的真实可写模式')
        ctl.signal.throwIfAborted()
        if (
          !(await confirmAction(
            '「' +
              plan.name +
              '」全部成功后将倒计时 ' +
              power.seconds +
              ' 秒，然后关闭这台电脑。未保存的内容可能丢失，请提前保存。',
            { title: '确认本次运行后关机', confirmText: '本次允许关机' },
          ))
        ) {
          status = '已取消执行'
          return
        }
        ctl.signal.throwIfAborted()
      }
      if (!configure && timer) {
        if (!time) throw Error('请选择定时时间')
        const [h, m] = time.split(':').map(Number)
        const at = new Date()
        at.setHours(h, m, 0, 0)
        if (at.getTime() <= Date.now()) at.setDate(at.getDate() + 1)
        const label = at.toLocaleString('zh-CN', { hour12: false }) + ' 启动'
        show({ ...empty, status: '等待定时' })
        message(label)
        await sleep(at.getTime() - Date.now(), ctl.signal)
        if (Date.now() - at.getTime() > 60000) throw Error('已错过启动时间，请重新定时')
      }
      const skipped = await sequence(
        configure
          ? {
              ...plan,
              steps: [
                { ...configure, map: '', route: '', enabled: true, repeats: 1, skip: false, confirmPatrol: true },
              ],
            }
          : plan,
        ctl.signal,
        executor(p, ctl.signal, ready, cached, undefined, (step, signal, wait) =>
          visitPatrol(step, signal, wait, settings),
        ),
        (text, row, done, total, detail) => {
          const countdown = detail?.countdown
          setRoundLabel(detail?.round ? '第 ' + detail.round + ' 轮' : '')
          const firstTick = countdown != null && countdown === power?.seconds
          if (firstTick && useUi.getState().page !== 'workflows') void useUi.getState().setPage('workflows')
          show({ row, done, total, status: countdown ? text : '执行中' })
          if (!countdown || firstTick || countdown === 5) message(text)
        },
        sleep,
        !configure && power
          ? async () => {
              const snapshot = await p.engine.snapshot()
              ctl.signal.throwIfAborted()
              if (!ready() || busy(snapshot)) throw Error('引擎未空闲，已取消关机')
              setCommitting(true)
              await p.engine.shutdown()
            }
          : undefined,
      )
      status = skipped ? '执行结束 · 跳过 ' + skipped + ' 次' : '全部完成'
    } catch (error) {
      status = ctl.signal.aborted
        ? '队列已停止'
        : error instanceof Error && error.message === '已返回工作流'
          ? '已返回工作流'
          : '执行中断'
      if (!ctl.signal.aborted && status !== '已返回工作流') {
        reason = error instanceof Error ? error.message : String(error)
        message(reason)
      }
    } finally {
      unsubscribe()
      setCommitting(false)
      setRoundLabel('')
      message(status)
      show((prev) => ({ ...prev, row: '', status }))
      const next =
        status === '已返回工作流'
          ? past
          : [
              new Date().toLocaleString('zh-CN') +
                '  ' +
                (configure ? '单项巡航' : plan.name) +
                ' · ' +
                status +
                (reason ? ' · ' + reason.slice(0, 160) : ''),
              ...past,
            ].slice(0, 40)
      setPast(next)
      try {
        localStorage.setItem(historyKey, JSON.stringify(next))
      } catch {
        warn('历史记录未保存')
      }
      controller.current = null
      lock(false)
      onActive(false)
    }
  }
  const selectedRoutes = ids.map((r) => routeNames.get(mid + '/' + r) || r)
  const live = snapshot.patrol?.active_plan
  const egg = snapshot.egg_thief
  const mapName = (m: string) => maps.find((item) => item.id === m)?.name || m || '尚未选择'
  return (
    <div
      className="wf"
      onKeyDown={(e) => {
        if (e.key === 'Escape' && picker) {
          e.preventDefault()
          pick(false)
        }
      }}
    >
      <header className="wf-tabs">
        <div>
          {plans.map((item) => (
            <button
              key={item.id}
              disabled={active}
              aria-pressed={item === plan}
              onClick={() => {
                if (item !== plan) choose(item)
              }}
              onDoubleClick={() => edit(true)}
            >
              <span title={item.name}>{item.name}</span>
            </button>
          ))}
        </div>
        <button disabled={active} title="新建方案" onClick={() => create()}>
          <Plus />
        </button>
        <span className="wf-spacer" />
        <button
          className="wf-info-toggle"
          aria-expanded={compactInfo}
          aria-controls="wf-info"
          title="运行信息与日志"
          onClick={() => setCompactInfo(!compactInfo)}
        >
          <PanelRight />
          {active ? progress.done + '/' + progress.total : '信息'}
        </button>
        <button disabled={active} title="重命名方案" onClick={() => edit(true)}>
          <Pencil />
        </button>
        <button disabled={active} title="复制方案" onClick={() => create(true)}>
          <Copy />
        </button>
        <button disabled={active} title="删除方案" onClick={remove}>
          <Trash2 />
        </button>
      </header>
      {editing && (
        <form
          className="wf-rename"
          onSubmit={(e) => {
            e.preventDefault()
            const name = String(new FormData(e.currentTarget).get('name')).trim()
            if (name) {
              update({ name })
              edit(false)
            }
          }}
        >
          <input
            key={plan.id}
            autoFocus
            defaultValue={plan.name}
            name="name"
            aria-label="方案名称"
            maxLength={30}
            required
          />
          <button>保存名称</button>
          <button type="button" onClick={() => edit(false)}>
            取消
          </button>
        </form>
      )}
      {warning && <div role="alert">{warning}</div>}
      <div className="wf-body">
        <main
          onPointerDown={() => {
            if (compactInfo) setCompactInfo(false)
          }}
        >
          <div className="wf-list">
            {!plan.steps.length && picker && <small className="wf-empty">点击下方任务，即可按顺序添加到这里。</small>}
            {!plan.steps.length && !picker && (
              <div className="wf-empty">
                <ListOrdered size={38} />
                <b>编排第一组任务</b>
                <small>按列表顺序执行勾选项，拖动手柄调整顺序。</small>
                <button className="wf-primary" onClick={() => pick(true)}>
                  <Plus />
                  添加任务
                </button>
              </div>
            )}
            <Rows
              steps={plan.steps}
              addInside={(key) => pick(true, key)}
              maps={maps}
              current={progress.row}
              locked={active}
              open={open}
              routeNames={routeNames}
              configure={(row, settings) => void run(row, settings)}
              patrolSummary={
                config?.ready
                  ? [
                      mapName(mid),
                      ids.length + ' 条线路',
                      setting(config, '快速扫描刷新') ? '快速扫描' : '标准扫描',
                      setting(config, '游戏内巡航HUD') === false ? 'HUD 关' : 'HUD 开',
                      setting(config, '巡航循环次数') === 0
                        ? '无限循环'
                        : String(setting(config, '巡航循环次数') ?? 1) + ' 轮',
                    ].join(' · ')
                  : '等待巡航配置'
              }
              toggle={(key) => setOpen(open.includes(key) ? open.filter((v) => v !== key) : [...open, key])}
              change={(steps) => {
                update({ steps })
                show(empty)
              }}
            />
          </div>
          {picker && (
            <Picker
              target={target}
              reset={() => setInside('')}
              steps={plan.steps}
              add={add}
              close={() => pick(false)}
            />
          )}
          {current?.kind === 'shutdown' && active && !committing && (
            <div className="wf-shutdown-note" role="alert">
              {progress.status} · 停止队列可取消关机
            </div>
          )}
          {timer && (
            <div className="wf-timer">
              <input
                aria-label="启动时间"
                type="time"
                value={time}
                disabled={active}
                onChange={(e) => setTime(e.target.value)}
              />
              <small>下次到点执行一次，请保持应用开启。</small>
            </div>
          )}
          <footer>
            <label>
              <input
                type="checkbox"
                checked={all}
                disabled={active || !selectable.length}
                onChange={() =>
                  update({
                    steps: plan.steps.map((s) =>
                      s.kind === 'shutdown'
                        ? s
                        : { ...s, enabled: !all, body: s.body?.map((r) => ({ ...r, enabled: !all })) },
                    ),
                  })
                }
              />
              全选
            </label>
            <button disabled={!plan.steps.length} onClick={() => setOpen(expanded ? [] : rows.map((s) => s.id))}>
              <ChevronsUpDown />
              {expanded ? '收起' : '展开'}全部
            </button>
            <button
              disabled={active}
              aria-pressed={picker}
              aria-controls="workflow-picker"
              aria-expanded={picker}
              onClick={() => pick(!picker)}
            >
              <Plus />
              添加任务
            </button>
            <span className="wf-spacer" />
            <button disabled={active} aria-pressed={timer} onClick={() => setTimer(!timer)}>
              <Clock3 />
              定时
            </button>
            {active ? (
              <button className="wf-stop" disabled={committing} onClick={() => controller.current?.abort()}>
                <Square />
                {committing ? '提交中…' : current?.kind === 'shutdown' ? '取消关机' : '停止队列'}
              </button>
            ) : (
              <button className="wf-primary" disabled={!enabled.length || (timer && !time)} onClick={() => void run()}>
                <Play />
                {timer ? '确认定时' : '开始执行'}
              </button>
            )}
          </footer>
        </main>
        <aside id="wf-info" className={compactInfo ? 'wf-info-open' : ''}>
          <section>
            <header>
              <strong>{progress.status}</strong>
              <span>{progress.total ? progress.done + ' / ' + progress.total : '已选 ' + chosen + ' 项'}</span>
            </header>
            <progress value={progress.done} max={progress.total || 1} />
            <dl>
              <dt>当前步骤</dt>
              <dd>{current ? [roundLabel, names[current.kind]].filter(Boolean).join(' · ') : '—'}</dd>
              <dt>引擎</dt>
              <dd>{connected ? (health?.simulate ? '模拟模式' : snapshot.phase) : '未连接'}</dd>
              <dt>地图</dt>
              <dd>{mapName(live?.map_id || mid)}</dd>
              <dt>{live ? '执行线路' : '已选线路'}</dt>
              <dd className="wf-routes">
                {!live && selectedRoutes.length > 1 ? (
                  <details>
                    <summary>{selectedRoutes.length} 条线路</summary>
                    <ul>
                      {selectedRoutes.map((name, i) => (
                        <li key={ids[i]}>{name}</li>
                      ))}
                    </ul>
                  </details>
                ) : (
                  live?.name || selectedRoutes[0] || '未勾选'
                )}
              </dd>
              {snapshot.task_kind === 'egg_thief' && egg ? (
                <>
                  <dt>蛋巢进度</dt>
                  <dd>
                    {egg.completed} / {egg.total}
                  </dd>
                </>
              ) : (
                ['当前航点', '发现计数', '配准状态']
                  .filter((k) => snapshot.info[k] != null)
                  .map((k) => (
                    <div key={k} style={{ display: 'contents' }}>
                      <dt>{k}</dt>
                      <dd>{String(snapshot.info[k])}</dd>
                    </div>
                  ))
              )}
            </dl>
            {active && <small>停止队列将取消后续步骤。已启动的巡航或偷蛋可用侧栏全局停止。</small>}
          </section>
          <section className="wf-log">
            <header>
              <button aria-pressed={!showPast} onClick={() => viewPast(false)}>
                执行日志
              </button>
              <button aria-pressed={showPast} onClick={() => viewPast(true)}>
                历史记录
              </button>
            </header>
            <div aria-live="polite">
              {lines.length ? (
                lines.map((line, i) => <p key={i}>{line}</p>)
              ) : (
                <small>{showPast ? '暂无历史记录' : '尚未执行任务'}</small>
              )}
            </div>
          </section>
        </aside>
      </div>
    </div>
  )
}
