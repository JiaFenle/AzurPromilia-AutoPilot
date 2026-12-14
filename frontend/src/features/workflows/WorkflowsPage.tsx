import WorkflowPage from '@/features/workflow/WorkflowPage'

/** 任务编排页：接入 PR #49 顺序任务编排执行器（巡航/刷闪/偷蛋/采集/录制/线路检查/等待/循环/关机）。 */
export function WorkflowsPage({ onActive = () => {} }: { onActive?: (value: boolean) => void }) {
  return <WorkflowPage onActive={onActive} />
}

export default WorkflowsPage
