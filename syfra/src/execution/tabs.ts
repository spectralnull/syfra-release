export const executionTabs = ['Fills', 'Orders', 'Funding', 'Activity'] as const
export type ExecutionTab = (typeof executionTabs)[number]

export function isExecutionTab(value: unknown): value is ExecutionTab {
  return executionTabs.some((tab) => tab === value)
}
