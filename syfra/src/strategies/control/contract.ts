import { isMonitorExecution, type MonitorExecution } from './monitorMethods'

export type MonitorAction = 'pause-monitor' | 'resume-monitor' | 'configure-monitor'
export type WorkerAction = 'start' | 'pause' | 'reset' | MonitorAction
export function isMonitorAction(value: unknown): value is MonitorAction {
  return value === 'pause-monitor' || value === 'resume-monitor' || value === 'configure-monitor'
}
export interface LiveStartTarget {
  venue: 'bingx' | 'bybit'
  environment: 'mainnet' | 'vst' | 'testnet'
  accountId: string
}
const serviceStates = [
  'active', 'activating', 'inactive', 'deactivating', 'failed', 'unknown', 'missing',
] as const
export interface LiveService {
  monitorCampaignId?: string | null
  bybitBracket?: boolean
  bingxProtection?: boolean
  bingxOrderTypes?: boolean
  state: (typeof serviceStates)[number]
}
export function isLiveService(value: unknown): value is LiveService {
  return !!value && typeof value === 'object' &&
    serviceStates.includes((value as LiveService).state) &&
    ((value as LiveService).bingxOrderTypes === undefined || typeof (value as LiveService).bingxOrderTypes === 'boolean') &&
    ((value as LiveService).bingxProtection === undefined ||
      typeof (value as LiveService).bingxProtection === 'boolean')
}
export interface WorkerCommand {
  action: WorkerAction
  expectedRevision: number
  requestId: string
  executionTarget?: LiveStartTarget
  campaignId?: string
  paperWalletId?: string
  monitorExecution?: MonitorExecution
}
export interface PeriodCommand {
  expectedRevision: number
  requestId: string
  periodEnd: string
}
export type Operation = WorkerCommand | PeriodCommand
export interface ComponentState {
  state: string
  reason?: string | null
  appliedRevision?: number | null
}
export interface WorkerControl {
  available: boolean
  liveService?: LiveService
  revision: number
  campaignId: string | null
  intent: 'start' | 'pause' | null
  lastResetRevision?: number
  lastCommand: {
    requestId: string
    action: WorkerAction | 'period' | 'research'
    revision: number
    requestedAt: string
  } | null
  periodEnd?: string | null
  monitorControlSupported?: boolean
  monitorPaused?: boolean
  monitorExecution?: MonitorExecution | null
  paperWalletId?: string
  paperEntries?: boolean
  mssPaperExecution?: boolean
  researchProfile?: { oosDays?: number; preset?: string; exitMode?: string } | null
  factory: ComponentState
  executor: ComponentState
  admission: ComponentState
  error?: string
}

function commandEnvelope(data: Record<string, unknown>) {
  return (
    typeof data.expectedRevision === 'number' &&
    Number.isSafeInteger(data.expectedRevision) &&
    data.expectedRevision >= 0 &&
    typeof data.requestId === 'string' &&
    /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(data.requestId)
  )
}

export function isWorkerCommand(value: unknown): value is WorkerCommand {
  if (!value || typeof value !== 'object') return false
  const data = value as Record<string, unknown>
  if (!commandEnvelope(data)) return false
  if (isMonitorAction(data.action)) {
    if (typeof data.campaignId !== 'string' || !/^[a-zA-Z0-9._-]{1,256}$/.test(data.campaignId)) return false
    const wallet = Object.hasOwn(data, 'paperWalletId')
    if (wallet && (typeof data.paperWalletId !== 'string' || !/^[a-z0-9][a-z0-9_-]{0,39}$/.test(data.paperWalletId))) return false
    if (data.action === 'configure-monitor')
      return Object.keys(data).length === (wallet ? 6 : 5) && isMonitorExecution(data.monitorExecution) &&
        !(wallet && (data.monitorExecution.protection || data.monitorExecution.entry.mode === 'fok' ||
          data.monitorExecution.exit.mode === 'fok'))
    return Object.keys(data).length === (wallet ? 5 : 4)
  }
  if (data.action !== 'start' && data.action !== 'pause' && data.action !== 'reset') return false
  if (!Object.hasOwn(data, 'executionTarget')) return Object.keys(data).length === 3
  const target = data.executionTarget as Partial<LiveStartTarget> | null
  if (data.action !== 'start' || Object.keys(data).length !== 4 || !target) return false
  return (
    typeof target === 'object' &&
    Object.keys(target).length === 3 &&
    typeof target.accountId === 'string' &&
    /^[A-Za-z0-9_-]{1,64}$/.test(target.accountId) &&
    (target.venue === 'bingx' || target.venue === 'bybit') &&
    (target.environment === 'mainnet' ||
      target.environment === (target.venue === 'bybit' ? 'testnet' : 'vst'))
  )
}

export function isPeriodCommand(value: unknown): value is PeriodCommand {
  if (!value || typeof value !== 'object') return false
  const data = value as Record<string, unknown>
  return (
    Object.keys(data).length === 3 &&
    commandEnvelope(data) &&
    typeof data.periodEnd === 'string' &&
    /^\d{4}-\d{2}-\d{2}$/.test(data.periodEnd) &&
    Number.isFinite(Date.parse(data.periodEnd)) &&
    new Date(data.periodEnd).toISOString().slice(0, 10) === data.periodEnd
  )
}

export function isWorkerControl(value: unknown): value is WorkerControl {
  if (!value || typeof value !== 'object') return false
  const state = value as WorkerControl
  const last = state.lastCommand
  const profile = state.researchProfile
  const days = profile?.oosDays
  return (
    typeof state.available === 'boolean' &&
    (state.error == null || typeof state.error === 'string') &&
    (state.periodEnd == null || typeof state.periodEnd === 'string') &&
    (state.liveService === undefined || isLiveService(state.liveService)) &&
    Number.isSafeInteger(state.revision) &&
    state.revision >= 0 &&
    (state.lastResetRevision === undefined ||
      (Number.isSafeInteger(state.lastResetRevision) && state.lastResetRevision >= 0 &&
        state.lastResetRevision <= state.revision)) &&
    (state.monitorControlSupported === undefined || typeof state.monitorControlSupported === 'boolean') &&
    (state.monitorPaused === undefined || typeof state.monitorPaused === 'boolean') &&
    (state.monitorExecution == null || isMonitorExecution(state.monitorExecution)) &&
    (state.paperWalletId == null || typeof state.paperWalletId === 'string') &&
    (state.paperEntries === undefined || typeof state.paperEntries === 'boolean') &&
    (state.mssPaperExecution === undefined || typeof state.mssPaperExecution === 'boolean') &&
    (profile == null || (typeof profile === 'object' && !Array.isArray(profile))) &&
    (days === undefined || (Number.isSafeInteger(days) && days > 0 && days <= 365)) &&
    (state.campaignId === null || typeof state.campaignId === 'string') &&
    [null, 'start', 'pause'].includes(state.intent) &&
    (last === null ||
      (last &&
        typeof last.requestId === 'string' &&
        (['start', 'pause', 'reset', 'period', 'research'].includes(last.action) || isMonitorAction(last.action)) &&
        Number.isSafeInteger(last.revision))) &&
    [state.factory, state.executor, state.admission].every(
      (item) =>
        item &&
        typeof item.state === 'string' &&
        (item.reason == null || typeof item.reason === 'string'),
    )
  )
}
