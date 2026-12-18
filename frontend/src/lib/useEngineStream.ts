import { useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { isTaskActive } from './patrol-state'
import { refreshConfigSchema, refreshLiveData } from './queries'
import { wsUrl } from './api'
import { eggThiefStatusKey } from './useEggThiefResults'
import type { ServerEvent } from './types'
import { useEngine } from '@/stores/engine'

/** 连接 /api/ws，把引擎事件写进 useEngine；断线指数退避重连（最长 5s）。 */
export function useEngineStream() {
  const qc = useQueryClient()
  useEffect(() => {
    let socket: WebSocket | null = null
    let retry = 0
    let timer: number | undefined
    let disposed = false
    const { setConnected, setSnapshot, setBoot } = useEngine.getState()

    const connect = () => {
      const active = new WebSocket(wsUrl())
      let realTaskSeen = false
      socket = active
      active.onopen = () => {
        if (disposed || socket !== active) return
        retry = 0
        setConnected(true)
        void qc.invalidateQueries({ queryKey: ['discovery-reviews'] })
        // 启动期网关占位响应会返回空地图表；连上真实后端后重取地图与航线，避免“已有地图/路线丢失”。
        void qc.invalidateQueries({ queryKey: ['maps'] })
        void qc.invalidateQueries({ queryKey: ['routes'] })
        refreshLiveData(qc)
      }
      active.onmessage = (ev) => {
        if (disposed || socket !== active) return
        let msg: ServerEvent
        try {
          msg = JSON.parse(ev.data)
        } catch {
          return
        }
        if (msg.type === 'state') {
          const previous = useEngine.getState().snapshot
          const wasActive = isTaskActive(previous)
          setSnapshot(msg.data)
          const egg = msg.data.egg_thief
          if (egg) {
            qc.setQueryData(eggThiefStatusKey(egg.map_id, egg.cycle_start), egg)
            if (previous.egg_thief?.results_revision !== egg.results_revision || previous.egg_thief?.cycle_start !== egg.cycle_start ||
                previous.egg_thief?.status !== egg.status) {
              void qc.invalidateQueries({ queryKey: ['egg-thief-results', egg.map_id] })
              void qc.invalidateQueries({ queryKey: ['egg-thief-candidates', egg.map_id] })
            }
          }
          if (wasActive !== isTaskActive(msg.data)) refreshLiveData(qc)
          // 初始化快照没有 recording_active；首个真实任务快照也补偿错过的就绪事件。
          if (!realTaskSeen && typeof msg.data.recording_active === 'boolean') {
            realTaskSeen = true
            void refreshConfigSchema(qc)
          }
        } else if (msg.type === 'discovery_review_changed') {
          void qc.invalidateQueries({ queryKey: ['discovery-reviews', msg.map_id] })
        } else if (msg.type === 'ui_preferences_changed') {
          void qc.invalidateQueries({ queryKey: ['ui-preferences'] })
        } else if (msg.type === 'boot') {
          setBoot(msg.stage, msg.error)
        } else if (msg.type === 'config_changed') {
          void refreshConfigSchema(qc)
        }
      }
      active.onclose = () => {
        if (disposed || socket !== active) return
        socket = null
        setConnected(false)
        timer = window.setTimeout(connect, Math.min(5000, 300 * 2 ** retry++))
      }
    }
    connect()
    return () => {
      disposed = true
      window.clearTimeout(timer)
      socket?.close()
      setConnected(false)
    }
  }, [qc])
}
