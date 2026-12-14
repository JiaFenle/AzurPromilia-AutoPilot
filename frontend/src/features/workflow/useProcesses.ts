import { api } from '../../lib/api'
import { useEngineCommand, useRecordedFollow, useRecordingCommand } from '../../lib/queries'
import { createProcesses } from './processes'

export function useProcesses() {
  const engine = useEngineCommand()
  const follow = useRecordedFollow('workflows')
  const record = useRecordingCommand()
  return createProcesses(api, {
    engine: engine.mutateAsync,
    follow: follow.mutateAsync,
    record: record.mutateAsync,
  })
}
