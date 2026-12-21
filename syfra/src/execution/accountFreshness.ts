import type { LiveAccount } from './contracts'

export const heartbeatLimitMs = 45_000
export const reconciliationLimitMs = 120_000

export function privateStreamChanged(account?: LiveAccount) {
  return account?.venue === 'bingx' &&
    account.error === 'BingX private stream changed during reconciliation. A fresh account read is required.'
}

export function needsStatusFollowUp(account?: LiveAccount) {
  if (!account?.connected || account.registered === false) return false
  if (account.error) return privateStreamChanged(account)
  return !!account.manualTickets?.some(ticket =>
    ticket.action === 'close' && ticket.limitPrice === null &&
    (ticket.status === 'queued' || (ticket.status === 'submitted' &&
      ['dispatching', 'open', 'partial', 'unknown', 'awaiting-fills'].includes(ticket.orderStatus ?? ''))))
}

function current(stamp: number | null | undefined, now: number, limit: number) {
  return stamp != null && stamp > 0 && stamp <= now && now - stamp <= limit
}

export function accountHeartbeat(
  account: Pick<LiveAccount, 'workerHeartbeatMs'> | undefined,
  shared: number | null | undefined,
) {
  return account?.workerHeartbeatMs === undefined ? shared : account.workerHeartbeatMs
}

export function accountFreshness(
  heartbeat: number | null | undefined,
  account: Pick<LiveAccount, 'lastReconciledMs' | 'error' | 'entryHold'> | undefined,
  now = Date.now(),
) {
  if (!current(heartbeat, now, heartbeatLimitMs)) return 'heartbeat'
  if (account?.error || account?.entryHold) return 'account-error'
  if (!current(account?.lastReconciledMs, now, reconciliationLimitMs)) return 'reconciliation'
  return 'current'
}

export function accountSnapshotCurrent(
  heartbeat: number | null | undefined,
  account: LiveAccount | undefined,
  now = Date.now(),
) {
  // Account reads can succeed while order or fill history reconciliation blocks entry admission.
  if (!account?.connected || !current(heartbeat, now, heartbeatLimitMs)) return false
  if (account.entryHold === 'unattributed-open-order' ||
      account.entryHold === 'order-pending-reconciliation' ||
      account.entryHold === 'fill-history-pending')
    return current(account.positionSnapshotMs, now, reconciliationLimitMs)
  return !account.error && current(account.positionSnapshotMs ?? account.lastReconciledMs, now, reconciliationLimitMs)
}
