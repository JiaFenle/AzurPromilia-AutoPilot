import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { api, type StoragePreview } from '@/lib/api'
import { confirmAction } from '@/lib/dialogs'
import { useHealth } from '@/lib/queries'

const sections = [
  ['缓存数据', 'corridors', 'resources'],
  ['运行数据', 'trace', 'logs', 'debug', 'reports', 'persistent'],
  ['发现证据', 'eggs', 'special'],
  ['其他', 'updates'],
]
const selectStyle = 'rounded-md border bg-background px-2 py-1.5 text-xs'

function size(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / 1048576).toFixed(2)} MiB`
}

export function StoragePage({ locked }: { locked: boolean }) {
  const [mid, setMid] = useState('')
  const [run, setRun] = useState('')
  const [days, setDays] = useState(0)
  const [selected, setSelected] = useState<string[]>([])
  const [preview, setPreview] = useState<StoragePreview>()
  const [message, setMessage] = useState('')
  const [pending, setPending] = useState(false)
  const queryClient = useQueryClient()
  const health = useHealth()
  const filters = { mid, run, days }
  const stats = useQuery({
    queryKey: ['storage', filters],
    queryFn: () => api.storageUsage(filters),
    refetchOnWindowFocus: false,
  })
  const groups = stats.data?.groups ?? {}
  const total = Object.values(groups).reduce((sum, row) => sum + row.size, 0)
  const blocked = locked || pending || health.data?.readonly !== false || stats.isFetching || stats.isError

  function reset(keys: string[] = []) {
    setPreview(undefined)
    setMessage('')
    setSelected(keys)
  }

  async function perform(clean: boolean) {
    setPending(true)
    setMessage('')
    try {
      if (!clean) {
        setPreview(await api.storagePreview(filters, selected))
        return
      }
      if (!preview?.count) return
      if (preview.corridors && !(await confirmAction('确认删除选中的走廊缓存？下次使用需要重新生成。'))) return
      const warning = `将永久删除 ${preview.count} 个文件，预计释放 ${size(preview.size)}。删除后不能恢复，继续吗？`
      if (!(await confirmAction(warning, { confirmText: '确认删除' }))) return
      const result = await api.storageCleanup(preview.token, preview.corridors)
      reset()
      setMessage(`已删除 ${result.count} 个文件（${size(result.size)}），跳过 ${result.skipped} 个。`)
      await queryClient.invalidateQueries({ queryKey: ['storage'] })
    } catch (error) {
      setMessage((error as Error).message)
      setPreview(undefined)
    } finally {
      setPending(false)
    }
  }

  function suggest() {
    reset(['trace', 'logs', 'debug', 'resources'].filter((key) => groups[key]?.available))
  }

  return (
    <section className="space-y-4 text-xs">
      <div className="flex items-center justify-between">
        <h2 className="text-xl font-semibold">存储管理</h2>
        <Button
          size="sm"
          variant="outline"
          disabled={pending || stats.isFetching}
          onClick={() => {
            reset()
            void stats.refetch()
          }}
        >
          重新统计
        </Button>
      </div>
      <p className="leading-relaxed text-muted-foreground">
        按文件修改时间筛选，不含游戏、模型与地图底图。选择地图或批次后，不计入无法归属的公共缓存。
      </p>
      <fieldset disabled={pending} className="flex flex-wrap gap-2">
        <select
          aria-label="文件时间"
          className={selectStyle}
          value={days}
          onChange={(event) => {
            reset()
            setDays(Number(event.target.value))
          }}
        >
          {[0, 3, 7, 15, 30].map((day) => (
            <option key={day} value={day}>
              {day ? `${day} 天以前` : '全部时间'}
            </option>
          ))}
        </select>
        <select
          aria-label="地图"
          className={selectStyle}
          value={mid}
          onChange={(event) => {
            reset()
            setMid(event.target.value)
            setRun('')
          }}
        >
          <option value="">全部地图</option>
          <option value="sprout_valley">新芽山谷</option>
          <option value="felis">弗利斯城邦</option>
        </select>
        <select
          aria-label="巡航批次"
          className={selectStyle}
          value={run}
          onChange={(event) => {
            reset()
            setRun(event.target.value)
          }}
        >
          <option value="">全部批次</option>
          {Object.entries(stats.data?.runs ?? {}).map(([id, map]) => (
            <option key={id} value={id}>
              {map || '未知地图'} · {id.startsWith('persistent_scan_') ? `常驻 ${id.slice(-15)}` : id.slice(0, 12)}
            </option>
          ))}
        </select>
      </fieldset>
      <div className="rounded-xl border bg-card p-4">
        <div className="flex justify-between text-sm font-semibold">
          <span>筛选范围内占用</span>
          <span>{stats.isFetching ? '统计中…' : size(total)}</span>
        </div>
        <div className="my-3 flex h-2 overflow-hidden rounded-full bg-muted">
          {Object.entries(groups).map(([key, row], index) => (
            <span
              key={key}
              title={`${row.title} · ${size(row.size)}`}
              style={{
                width: `${(100 * row.size) / Math.max(1, total)}%`,
                background: `hsl(${200 + index * 24} 65% 58%)`,
              }}
            />
          ))}
        </div>
        {sections.map(([title, ...keys]) => (
          <div key={title} className="mt-4 space-y-1">
            <h3 className="font-medium text-muted-foreground">{title}</h3>
            {keys.map((key) => {
              const row = groups[key]
              if (!row) return null
              const checked = selected.includes(key)
              return (
                <label className="flex flex-wrap items-center gap-2 border-b py-2 last:border-none" key={key}>
                  <input
                    type="checkbox"
                    className="accent-primary"
                    disabled={blocked || !row.available}
                    checked={checked}
                    onChange={() => reset(checked ? selected.filter((item) => item !== key) : [...selected, key])}
                  />
                  <span>{row.title}</span>
                  <span className="text-muted-foreground">{row.count} 项</span>
                  <span className="ml-auto text-muted-foreground">
                    {row.protected ? '受保护' : `可清 ${size(row.available)}`}
                  </span>
                  <span className="w-24 text-right tabular-nums">{size(row.size)}</span>
                </label>
              )
            })}
          </div>
        ))}
      </div>
      <p className="text-muted-foreground">
        清理日志和截图会减少诊断信息，旧更新包删除后需重新下载。发现证据、报告和标注始终保留。
      </p>
      {preview && (
        <div className="space-y-2 rounded-lg border p-3">
          <strong>
            预计删除 {preview.count} 项 · {size(preview.size)} · 预览 3 分钟内有效
          </strong>
          <div className="max-h-36 overflow-auto break-all text-muted-foreground">
            {preview.files.map((file) => (
              <p key={file}>{file}</p>
            ))}
            {preview.count > 20 && '仅展示前 20 项'}
          </div>
        </div>
      )}
      <p role="status">
        {stats.error?.message ||
          message ||
          (locked ? '任务进行中，请停止后再清理。' : health.data?.readonly ? '只读会话不可清理。' : '')}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={blocked} onClick={suggest}>
          选择建议清理项
        </Button>
        <Button size="sm" disabled={blocked || !selected.length} onClick={() => void perform(false)}>
          预览清理
        </Button>
        <Button
          size="sm"
          variant="destructive"
          disabled={blocked || !preview?.count}
          onClick={() => void perform(true)}
        >
          确认清理
        </Button>
      </div>
    </section>
  )
}
