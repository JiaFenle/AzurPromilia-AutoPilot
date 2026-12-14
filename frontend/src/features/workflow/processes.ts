import type { api } from '../../lib/api'
import type { useEngineCommand, useRecordedFollow, useRecordingCommand } from '../../lib/queries'
import type { TakeoffMode } from '../../lib/types'

type Client = Pick<
  typeof api,
  | 'workflowShutdown'
  | 'maps'
  | 'gates'
  | 'configSchema'
  | 'routes'
  | 'health'
  | 'perceptionModels'
  | 'snapshot'
  | 'logs'
  | 'lastResult'
  | 'manualObservation'
  | 'gathering'
  | 'runScheduleNow'
  | 'recording'
  | 'recordingDraft'
  | 'recordingSaveMacro'
  | 'eggThiefCandidates'
  | 'eggThiefPreview'
  | 'eggThiefStart'
  | 'eggThiefStatus'
  | 'eggThiefSkip'
  | 'eggThiefResults'
  | 'eggThiefHistory'
  | 'shinyLabStatus'
  | 'shinyLabProbeStart'
  | 'shinyLabProbeStop'
  | 'shinyLabSelfTest'
  | 'shinyLabNoMeshStart'
  | 'shinyLabMeshStart'
  | 'shinyLabStartRoute'
  | 'shinyWorkshopPlan'
  | 'shinyPlusPlan'
  | 'shinyWorkshopHistory'
  | 'routeGenerate'
  | 'playbackCheck'
  | 'routeCheck'
  | 'shinyLabTrackASimulate'
  | 'shinyLabTrackBPlan'
>

type Commands = {
  engine: ReturnType<typeof useEngineCommand>['mutateAsync']
  follow: ReturnType<typeof useRecordedFollow>['mutateAsync']
  record: ReturnType<typeof useRecordingCommand>['mutateAsync']
}

function perception(fingerprint?: string) {
  return fingerprint === undefined ? {} : { expected_perception: fingerprint }
}

// 仅转交调用。启动回执不代表执行完成。此处不轮询、不重试、不写配置、不自动停止引擎。
export function createProcesses(client: Client, commands: Commands) {
  return {
    patrol: {
      label: '巡航',
      start: (fingerprint?: string) =>
        commands.engine(fingerprint === undefined ? 'start' : { action: 'start', ...perception(fingerprint) }),
      loop: (rounds: number, fingerprint?: string) =>
        commands.engine({ action: 'start', forced_rounds: rounds, ...perception(fingerprint) }),
      recover: (token: string, fingerprint?: string) =>
        commands.engine({ action: 'start', recovery_token: token, ...perception(fingerprint) }),
      runSchedule: client.runScheduleNow,
      lastResult: client.lastResult,
    },
    follow: {
      label: '录制跟飞',
      // 沿用原有选择检查、预检和单次启动，不保存票据。
      start: (target: Parameters<Commands['follow']>[0]) => commands.follow(target),
    },
    recording: {
      label: '手动录制',
      start: (mid: string, mode: TakeoffMode) => commands.record({ action: 'start', mid, mode }),
      stop: (session: string) => commands.record({ action: 'stop', session }),
      cancel: (session: string) => commands.record({ action: 'cancel', session }),
      status: client.recording,
      draft: client.recordingDraft,
      save: client.recordingSaveMacro,
    },
    eggThief: {
      label: '偷蛋',
      candidates: client.eggThiefCandidates,
      preview: client.eggThiefPreview,
      start: client.eggThiefStart,
      status: client.eggThiefStatus,
      skip: client.eggThiefSkip,
      results: client.eggThiefResults,
      history: client.eggThiefHistory,
    },
    shiny: {
      label: '刷闪工坊',
      plan: client.shinyWorkshopPlan,
      plusPlan: client.shinyPlusPlan,
      history: client.shinyWorkshopHistory,
      status: client.shinyLabStatus,
      // 原启动接口可能保存路线并切换地图，必须由调用方明确选择。
      startRoute: client.shinyLabStartRoute,
      startMesh: client.shinyLabMeshStart,
      startNoMesh: client.shinyLabNoMeshStart,
    },
    probe: {
      label: '刷闪探测',
      start: client.shinyLabProbeStart,
      stop: client.shinyLabProbeStop,
      selfTest: client.shinyLabSelfTest,
    },
    routes: {
      label: '路线规划与检查',
      generate: client.routeGenerate,
      check: client.routeCheck,
      playbackCheck: client.playbackCheck,
      simulate: client.shinyLabTrackASimulate,
      plan: client.shinyLabTrackBPlan,
    },
    // 采集随巡航执行，常驻观测由原程序管理。这里只读，不替用户开关功能。
    gathering: { label: '采集记录', read: client.gathering },
    observation: { label: '常驻观测', read: client.manualObservation },
    engine: {
      label: '引擎',
      shutdown: client.workflowShutdown,
      maps: client.maps,
      gates: client.gates,
      config: client.configSchema,
      routes: client.routes,
      health: client.health,
      models: client.perceptionModels,
      snapshot: client.snapshot,
      logs: client.logs,
      pause: () => commands.engine('pause'),
      resume: () => commands.engine('resume'),
      stop: () => commands.engine('stop'),
    },
  } as const
}
