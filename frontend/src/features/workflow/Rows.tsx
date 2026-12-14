import { useState } from 'react'
import {
  ArrowDown,
  Repeat2,
  Power,
  CornerDownRight,
  Undo2,
  GitBranch,
  ArrowUp,
  CheckCheck,
  ChevronDown,
  ChevronsDown,
  GripHorizontal,
  Plus,
  Compass,
  Copy,
  Egg,
  GripVertical,
  Hourglass,
  Mic,
  Route,
  Sprout,
  Swords,
  Trash2,
  Search,
} from 'lucide-react'
import { useRoutes } from '../../lib/queries'
import type { MapSummary } from '../../lib/types'
import { names, copyStep, flatten, type Kind, type Step } from './queue'

const icons = {
  loop: Repeat2,
  shutdown: Power,
  patrol: Compass,
  farm: Swords,
  follow: Route,
  egg: Egg,
  check: CheckCheck,
  gather: Sprout,
  wait: Hourglass,
  record: Mic,
}
const hints = {
  loop: '按顺序重复执行一组任务',
  shutdown: '全部成功后关闭电脑，只能放在队尾',
  patrol: '在原巡航页配置和执行，结束后返回工作流',
  farm: '执行刷闪页已勾选的刷闪线路',
  follow: '沿用原有录制跟飞预检，启动前需要确认',
  egg: '新芽山谷或弗利斯城邦，按顺序选择已确认且可执行的蛋巢',
  check: '验证一条已保存线路，不启动游戏任务',
  gather: '读取该地图当前累计采集记录',
  wait: '等待指定时间再执行下一项',
  record: '按时长录制手动操作，结束后在线路页复核保存',
}

const groups: { title: string; kinds: Kind[] }[] = [
  { title: '巡航与探索', kinds: ['patrol', 'farm', 'egg'] },
  { title: '线路与录制', kinds: ['check', 'record', 'follow'] },
  { title: '编程控制', kinds: ['loop', 'wait'] },
  { title: '统计与收尾', kinds: ['gather', 'shutdown'] },
]
export function Picker({
  steps,
  add,
  close,
  target,
  reset,
}: {
  steps: Step[]
  add: (kind: Kind) => void
  close: () => void
  target: string
  reset: () => void
}) {
  const [search, setSearch] = useState('')
  const [folded, fold] = useState<string[]>([])
  const [height, resize] = useState(48)
  const query = search.trim().toLowerCase()
  const placeholders = ['条件判断', '跳出循环', '继续下一轮'].filter(
    (text) => text.includes(query) || '编程控制'.includes(query),
  )
  const visible = groups
    .map(({ title, kinds }) => ({
      title,
      kinds: kinds.filter((k) => [title, names[k], k].some((text) => text.toLowerCase().includes(query))),
    }))
    .filter((group) => group.kinds.length || (group.title === '编程控制' && placeholders.length > 0))
  const clamp = (value: number) => resize(Math.round(Math.min(76, Math.max(24, value))))
  return (
    <section className="wf-picker" id="workflow-picker" aria-label="任务库" style={{ flexBasis: height + '%' }}>
      <div
        className="wf-resize"
        role="separator"
        tabIndex={0}
        aria-label="调整任务库高度"
        aria-valuemin={24}
        aria-valuemax={76}
        aria-valuenow={height}
        onKeyDown={(e) => {
          if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
            e.preventDefault()
            clamp(height + (e.key === 'ArrowUp' ? 5 : -5))
          }
        }}
        onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
        onPointerMove={(e) => {
          if (!e.currentTarget.hasPointerCapture(e.pointerId)) return
          const panel = e.currentTarget.parentElement!
          const bottom = panel.getBoundingClientRect().bottom
          clamp(((bottom - e.clientY + 6) * 100) / panel.parentElement!.clientHeight)
        }}
      >
        <GripHorizontal size={15} />
      </div>
      <header>
        {target && (
          <button className="wf-target" onClick={reset} title="切换到队尾添加">
            循环内 · 退出
          </button>
        )}
        <label>
          <Search size={17} />
          <input
            autoFocus
            type="search"
            aria-label="搜索任务"
            placeholder="搜索任务…"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value)
              fold([])
            }}
          />
        </label>
        <button title="收起任务库" onClick={close}>
          <ChevronsDown />
        </button>
      </header>
      <div className="wf-catalog">
        {!visible.length && <small>未找到匹配的任务，请尝试其他关键词。</small>}
        {visible.map(({ title, kinds }) => {
          const closed = folded.includes(title)
          return (
            <section key={title}>
              <button
                className="wf-group"
                aria-expanded={!closed}
                onClick={() => fold(closed ? folded.filter((v) => v !== title) : [...folded, title])}
              >
                <ChevronDown className={closed ? '-rotate-90' : ''} />
                {title}
                <small>({kinds.length + (title === '编程控制' ? placeholders.length : 0)})</small>
              </button>
              {!closed && (
                <div className="wf-grid">
                  {kinds.map((k) => {
                    const Icon = icons[k]
                    const count = flatten(steps).filter((s) => s.kind === k).length
                    return (
                      <button
                        key={k}
                        disabled={(k === 'shutdown' && count > 0) || (!!target && k === 'loop')}
                        title={hints[k]}
                        onClick={() => add(k)}
                      >
                        <Plus />
                        <Icon />
                        <span>{names[k]}</span>
                        {count > 0 && <small aria-label={'已添加 ' + count + ' 项'}>{count}</small>}
                      </button>
                    )
                  })}
                  {title === '编程控制' &&
                    placeholders.map((name) => (
                      <button key={name} disabled title="暂未开放">
                        <GitBranch />
                        <span>{name}</span>
                        <small>待开放</small>
                      </button>
                    ))}
                </div>
              )}
            </section>
          )
        })}
      </div>
    </section>
  )
}
function NumberField({
  label,
  value,
  max,
  min = 1,
  onChange,
}: {
  label: string
  value: number
  min?: number
  max: number
  onChange: (n: number) => void
}) {
  return (
    <label>
      {label}
      <input
        type="number"
        min={min}
        max={max}
        defaultValue={value}
        onChange={(e) => {
          if (e.target.validity.valid && e.target.value) onChange(e.target.valueAsNumber)
        }}
        onBlur={(e) => {
          e.target.value = String(value)
        }}
      />
    </label>
  )
}
function Fields({
  s,
  maps,
  patch,
  configure,
  patrolSummary,
}: Pick<Props, 'maps' | 'configure' | 'patrolSummary'> & { s: Step; patch: (change: Partial<Step>) => void }) {
  const { data } = useRoutes(s.map)
  const routes = data?.route_store?.routes ?? []
  const kind = s.kind
  if (kind === 'loop')
    return (
      <div className="wf-fields">
        <NumberField label="循环次数" max={999} value={s.repeats} onChange={(repeats) => patch({ repeats })} />
        <NumberField label="轮间等待（秒）" min={0} max={3600} value={s.gap} onChange={(gap) => patch({ gap })} />
        <small>每轮按顺序执行组内勾选项。停用循环会跳过整组，解散循环会保留任务。</small>
      </div>
    )
  if (kind === 'shutdown')
    return (
      <div className="wf-fields">
        <NumberField
          label="关机倒计时（秒）"
          min={15}
          max={300}
          value={s.seconds}
          onChange={(seconds) => patch({ seconds })}
        />
        <small>需单独勾选。全部成功后开始倒计时，期间可停止队列取消关机。请提前保存文件。</small>
      </div>
    )
  const binding = ['farm', 'follow'].includes(kind) || (kind === 'patrol' && !!s.map)
  const missing = s.route && !routes.some((r) => r.id === s.route)
  return (
    <div className="wf-fields">
      <small>
        {hints[kind]}
        {kind !== 'patrol' && binding && '。请使用单图、单轮并关闭自动关机。指定线路时，原页面必须仅勾选该线路。'}
      </small>
      {kind === 'patrol' && (
        <>
          <div className="wf-patrol-links">
            <span>巡航页当前配置 · {patrolSummary}</span>
            <button type="button" onClick={() => configure(s, false)}>
              <Route />
              去选地图与线路
            </button>
            <button type="button" onClick={() => configure(s, true)}>
              <Compass />
              去巡航设置
            </button>
          </div>
          <label>
            启动方式
            <select
              value={s.confirmPatrol ? 'confirm' : 'auto'}
              onChange={(e) => patch({ confirmPatrol: e.target.value === 'confirm' })}
            >
              <option value="auto">按原页配置自动开始</option>
              <option value="confirm">到巡航页确认后开始</option>
            </select>
          </label>
          <label>
            巡航循环
            <select
              value={s.forceRounds ? 'force' : 'current'}
              onChange={(e) => patch({ forceRounds: e.target.value === 'force' ? 1 : undefined })}
            >
              <option value="current">沿用巡航设置</option>
              <option value="force">本次强制循环</option>
            </select>
          </label>
          {!!s.forceRounds && (
            <NumberField
              label="强制循环轮数"
              max={999}
              value={s.forceRounds}
              onChange={(forceRounds) => patch({ forceRounds })}
            />
          )}
          <label>
            启动前核对
            <select
              value={s.map ? 'bind' : 'current'}
              onChange={(e) => patch({ map: e.target.value === 'bind' ? (maps[0]?.id ?? '') : '', route: '' })}
            >
              <option value="current">跟随原页选择</option>
              <option value="bind" disabled={!maps.length}>
                限定地图或单条线路
              </option>
            </select>
          </label>
          <small>
            地图、线路、扫描和 HUD 共用原页设置。单独去配置时不会启动队列。
            {s.forceRounds ? '强制循环沿用原页规则，报错后也会继续下一轮。' : ''}
          </small>
        </>
      )}
      {kind !== 'wait' && (kind !== 'patrol' || binding) && (
        <label>
          地图
          <select value={s.map} onChange={(e) => patch({ map: e.target.value, route: '' })}>
            {!maps.some((m) => m.id === s.map) && <option value={s.map}>{s.map || '请选择'}</option>}
            {maps
              .filter((m) => kind !== 'egg' || ['felis', 'sprout_valley'].includes(m.id))
              .map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
          </select>
        </label>
      )}
      {(kind === 'check' || binding) && (
        <label>
          线路
          <select value={s.route} onChange={(e) => patch({ route: e.target.value })}>
            <option value="">{binding ? '跟随当前勾选' : '请选择线路'}</option>
            {missing && <option value={s.route}>线路不可用</option>}
            {routes.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>
        </label>
      )}
      {kind === 'egg' && (
        <NumberField label="蛋巢上限" max={100} value={s.limit} onChange={(limit) => patch({ limit })} />
      )}
      {(kind === 'wait' || kind === 'record') && (
        <NumberField label="时长（秒）" max={86400} value={s.seconds} onChange={(seconds) => patch({ seconds })} />
      )}
      {kind === 'record' && (
        <label>
          起飞方式
          <select value={Number(s.jump)} onChange={(e) => patch({ jump: e.target.value === '1' })}>
            <option value="0">连续跳跃</option>
            <option value="1">长按跳跃</option>
          </select>
        </label>
      )}
      {kind !== 'record' && (
        <NumberField label="重复次数" max={99} value={s.repeats} onChange={(repeats) => patch({ repeats })} />
      )}
      <NumberField label="执行后间隔（秒）" min={0} max={3600} value={s.gap} onChange={(gap) => patch({ gap })} />
      <label>
        失败时
        <select value={Number(s.skip)} onChange={(e) => patch({ skip: e.target.value === '1' })}>
          <option value="0">停止队列</option>
          <option value="1">跳过本次</option>
        </select>
      </label>
    </div>
  )
}

interface Props {
  steps: Step[]
  maps: MapSummary[]
  current: string
  locked: boolean
  open: string[]
  toggle: (id: string) => void
  change: (steps: Step[]) => void
  routeNames: Map<string, string>
  configure: (step: Step, settings: boolean) => void
  patrolSummary: string
  addInside: (id: string) => void
  takeOut?: (index: number) => void
}
export function Rows({
  steps,
  maps,
  current,
  locked,
  open,
  toggle,
  change,
  routeNames,
  configure,
  patrolSummary,
  addInside,
  takeOut,
}: Props) {
  const [drag, setDrag] = useState('')
  const [over, setOver] = useState('')
  function move(from: number, to: number) {
    if (locked || from < 0 || from === to || to < 0 || to >= steps.length) return
    if (steps[from].kind === 'shutdown' || steps[to].kind === 'shutdown') return
    const next = steps.slice()
    next.splice(to, 0, ...next.splice(from, 1))
    change(next)
  }
  function putInside(from: number, to: number) {
    const item = steps[from],
      group = steps[to]
    if (locked || !item || item.body || item.kind === 'shutdown' || !group.body) return
    change(steps.filter((r) => r !== item).map((r) => (r === group ? { ...r, body: [...group.body!, item] } : r)))
  }
  return steps.map((s, i) => {
    const Icon = icons[s.kind]
    const expanded = open.includes(s.id)
    const power = s.kind === 'shutdown'
    const group = s.body
    const running = group?.some((row) => row.id === current)
    const summaryText = group
      ? group.filter((r) => r.enabled).length +
        ' / ' +
        group.length +
        ' 项 · ' +
        s.repeats +
        ' 轮' +
        (s.gap ? ' · 轮间 ' + s.gap + ' 秒' : '')
      : power
        ? s.enabled
          ? '全部成功后 · ' + s.seconds + ' 秒倒计时'
          : '未启用 · 需单独勾选'
        : ''
    const patch = (diff: Partial<Step>) => change(steps.map((r) => (r.id === s.id ? { ...r, ...diff } : r)))
    const summary =
      summaryText ||
      [
        s.kind === 'patrol' && (s.confirmPatrol ? '原页确认' : '原页自动开始'),
        s.kind === 'patrol' && !s.map && !s.forceRounds && patrolSummary,
        s.kind === 'patrol' && s.forceRounds && '强制循环 ' + s.forceRounds + ' 轮',
        s.kind !== 'wait' &&
          (s.kind !== 'patrol' || !!s.map) &&
          (maps.find((m) => m.id === s.map)?.name || s.map || '未选地图'),
        (s.kind !== 'patrol' || !!s.map) &&
          ['patrol', 'farm', 'follow', 'check'].includes(s.kind) &&
          (s.route ? routeNames.get(s.map + '/' + s.route) || s.route : s.kind === 'check' ? '待选线路' : '当前勾选'),
        s.kind === 'egg' && '最多 ' + s.limit + ' 个蛋巢',
        ['wait', 'record'].includes(s.kind) && s.seconds + ' 秒',
        s.repeats > 1 && '重复 ' + s.repeats + ' 次',
        s.gap > 0 && '间隔 ' + s.gap + ' 秒',
        s.skip && '失败跳过',
      ]
        .filter(Boolean)
        .join('  ·  ')
    return (
      <article
        key={s.id}
        id={'workflow-step-' + s.id}
        className={
          'wf-row ' +
          (group ? 'wf-loop ' : power ? 'wf-power ' : '') +
          (current === s.id || running ? 'active ' : '') +
          (over === s.id ? 'over' : '')
        }
        onDragOver={(e) => {
          if (drag) {
            e.preventDefault()
            setOver(s.id)
          }
        }}
        onDrop={(e) => {
          e.preventDefault()
          move(
            steps.findIndex((r) => r.id === drag),
            i,
          )
          setDrag('')
          setOver('')
        }}
      >
        <div className="wf-line">
          <span
            draggable={!locked && !power}
            title={power ? '固定在队尾' : '拖动排序'}
            className="wf-grip"
            onDragStart={(e) => {
              e.dataTransfer.setData('text/plain', s.id)
              setDrag(s.id)
            }}
            onDragEnd={() => {
              setDrag('')
              setOver('')
            }}
          >
            {power ? <span className="inline-block w-4" /> : <GripVertical size={16} />}
          </span>
          <input
            type="checkbox"
            checked={s.enabled}
            disabled={locked}
            aria-label={power ? '启用关机' : '启用第 ' + (i + 1) + ' 项'}
            onChange={() => patch({ enabled: !s.enabled })}
          />
          <button
            className="wf-summary"
            aria-expanded={expanded}
            style={{ opacity: s.enabled ? 1 : 0.55 }}
            onClick={() => toggle(s.id)}
          >
            <Icon size={17} />
            <b>{names[s.kind]}</b>
            <small title={summary}>{summary}</small>
            <ChevronDown className={expanded ? 'rotate-180' : ''} />
          </button>
        </div>
        {expanded && (
          <fieldset disabled={locked}>
            <Fields s={s} maps={maps} patch={patch} configure={configure} patrolSummary={patrolSummary} />
            <div className="wf-actions">
              {!power && (
                <>
                  {takeOut && (
                    <button onClick={() => takeOut(i)}>
                      <Undo2 />
                      移出循环
                    </button>
                  )}
                  {!group && !takeOut && steps.some((r) => r.body) && (
                    <label>
                      移入循环
                      <select aria-label="移入循环" value="" onChange={(e) => putInside(i, Number(e.target.value))}>
                        <option value="" disabled>
                          选择
                        </option>
                        {steps.map(
                          (r, j) =>
                            r.body && (
                              <option key={r.id} value={j}>
                                第 {j + 1} 项
                              </option>
                            ),
                        )}
                      </select>
                    </label>
                  )}
                  <button disabled={i === 0} onClick={() => move(i, i - 1)}>
                    <ArrowUp />
                    上移
                  </button>
                  <button
                    disabled={i === steps.length - 1 || steps[i + 1]?.kind === 'shutdown'}
                    onClick={() => move(i, i + 1)}
                  >
                    <ArrowDown />
                    下移
                  </button>
                  <button onClick={() => change([...steps.slice(0, i + 1), copyStep(s), ...steps.slice(i + 1)])}>
                    <Copy />
                    复制
                  </button>
                </>
              )}
              <button onClick={() => change([...steps.slice(0, i), ...(group ?? []), ...steps.slice(i + 1)])}>
                <Trash2 />
                {group ? '解散循环' : '移除'}
              </button>
            </div>
          </fieldset>
        )}
        {group && (
          <div
            className="wf-loop-body"
            onDragOver={(e) => {
              if (drag) {
                e.stopPropagation()
                e.preventDefault()
              }
            }}
            onDrop={(e) => {
              if (drag) {
                e.stopPropagation()
                e.preventDefault()
                putInside(
                  steps.findIndex((r) => r.id === drag),
                  i,
                )
                setDrag('')
                setOver('')
              }
            }}
          >
            <Rows
              steps={group}
              maps={maps}
              current={current}
              locked={locked}
              open={open}
              toggle={toggle}
              routeNames={routeNames}
              configure={configure}
              patrolSummary={patrolSummary}
              addInside={addInside}
              change={(body) => patch({ body })}
              takeOut={(j) =>
                change([
                  ...steps.slice(0, i),
                  { ...s, body: group.filter((_, k) => j !== k) },
                  group[j],
                  ...steps.slice(i + 1),
                ])
              }
            />
            <button className="wf-add-inside" disabled={locked} onClick={() => addInside(s.id)}>
              <CornerDownRight />
              循环内添加任务
            </button>
          </div>
        )}
      </article>
    )
  })
}
