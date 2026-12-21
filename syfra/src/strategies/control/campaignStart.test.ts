import { describe, expect, it } from 'vitest'
import type { LiveAccount } from '../../execution/contracts'
import { campaignStart } from './campaignStart'
import type { WorkerControl } from './contract'
import { workerSummary } from './workerSummary'

const completed: WorkerControl = {
  available: true, intent: 'start', revision: 9, campaignId: 'campaign', lastCommand: null,
  paperEntries: false,
  factory: { state: 'completed' },
  executor: { state: 'running', appliedRevision: 9 },
  admission: { state: 'signals_only', appliedRevision: 9 },
  liveService: { state: 'active' },
}
const allocated = {
  manualUsdt: '40', monitorUsdt: '60', manualUsedUsdt: '0', monitorUsedUsdt: '0',
  manualAvailableUsdt: '40', monitorAvailableUsdt: '60',
}
const account: LiveAccount = {
  allocation: allocated,
  id: 'desk', alias: 'Desk', venue: 'bingx', environment: 'mainnet', connected: true,
  mode: 'live', campaignId: 'campaign', authorizedPolicyRef: 'a'.repeat(64), policy: null,
  equity: null, available: null, realizedPnl: null, unrealizedPnl: null, accountTag: null,
  lastReconciledMs: 1, lastSignalMs: null, error: null,
  orders: [], positions: [], fills: [], funding: [], activity: [],
}
const live = {
  view: { venue: 'bingx' as const, accountId: account.id }, readError: '', account, liveStale: false,
  status: { live: { signalVenue: 'bybit' as const, revision: 1, workerHeartbeatMs: 1, accounts: [account] }, paper: null },
}
const paper = { ...live, view: { venue: 'paper' as const, accountId: '' } }

describe('Start Factory control', () => {
  it('disables duplicate starts for running and completed research while the selected stack is active', () => {
    for (const state of ['running', 'completed']) {
      const status = { ...completed, factory: { state } }
      expect(campaignStart(status, live).disabled).toBe(true)
      expect(campaignStart({
        ...status, paperEntries: true, admission: { state: 'accepting', appliedRevision: 9 },
      }, paper).disabled).toBe(true)
    }
  })
  it('requires the selected live account to have a positive Monitor allocation before starting', () => {
    const stopped = { ...completed, liveService: { state: 'inactive' as const } }
    for (const allocation of [null, { ...allocated, monitorUsdt: '0' }]) {
      expect(campaignStart(stopped, { ...live, account: { ...account, allocation } })).toMatchObject({
        disabled: true, detail: expect.stringContaining('saldo do Monitor'),
      })
      expect(campaignStart({ ...stopped, paperEntries: true, intent: 'pause' },
        { ...paper, account: { ...account, allocation } }).disabled).toBe(false)
    }
  })
  it('allows recovery of the selected executor with an old heartbeat without starting another campaign', () => {
    expect(campaignStart({ ...completed, liveService: { state: 'inactive' } }, {
      ...live, liveStale: true,
    })).toMatchObject({
      label: 'Iniciar executor BingX', disabled: false,
      target: { venue: 'bingx', accountId: 'desk', environment: 'mainnet' },
    })
    expect(campaignStart(completed, { ...live, liveStale: true })).toMatchObject({
      disabled: true, detail: expect.stringContaining('aguardando heartbeat atual'),
    })
  })
  it('distinguishes private stream warmup and venue failures from a delayed worker or account read', () => {
    const now = Date.now()
    const detail = (accountError: string | null, heartbeat: number, reconciled: number) =>
      campaignStart(completed, {
        ...live,
        account: { ...account, error: accountError, lastReconciledMs: reconciled },
        status: { ...live.status, live: { ...live.status.live, workerHeartbeatMs: heartbeat } },
      }).detail
    const warmup = 'BingX private stream is connecting. Live entries await reconciliation.'
    const changed = 'BingX private stream changed during reconciliation. A fresh account read is required.'
    for (const error of [warmup, changed]) expect(detail(error, now, now)).toContain('conciliando o stream privado')
    const failure = 'BingX private stream connection unavailable. Live entries are suspended.'
    expect(detail(failure, now, now)).toContain(failure)
    expect(detail(warmup, now - 46_000, now)).toContain('aguardando heartbeat atual')
    expect(detail(null, now, now - 121_000)).toContain('aguardando conciliação atual')
    expect(detail(null, now, now)).toContain('Conta conciliada para esta campanha')
  })
  it('allows recovery of a missing monitor even when the Factory completed', () => {
    const status = { ...completed, executor: { state: 'stale' } }
    expect(campaignStart(status, live).disabled).toBe(false)
    expect(campaignStart(status, paper)).toMatchObject({ disabled: true, detail: expect.stringContaining('conta live') })
    expect(campaignStart({ ...status, paperEntries: true }, paper).disabled).toBe(false)
    expect(campaignStart(status, paper).target).toBeUndefined()
  })
  it('treats a degraded monitor with a current heartbeat as already started and preserves its warning', () => {
    const degraded = {
      ...completed, executor: { state: 'degraded', appliedRevision: 9, reason: 'Market data delayed.' },
    }
    expect(campaignStart(degraded, live).disabled).toBe(true)
    expect(workerSummary(degraded, true)).toContain('Monitor degradado')
    expect(campaignStart({ ...degraded, liveService: { state: 'inactive' } }, live)).toMatchObject({
      label: 'Iniciar executor BingX', disabled: false,
    })
  })
  it('waits for the current Monitor revision or campaign without submitting a duplicate Start', () => {
    for (const revision of [8, 9]) {
      const waiting = {
        ...completed, executor: { state: 'warming', appliedRevision: revision },
        admission: { state: revision === 9 ? 'signals_only' : 'warming', appliedRevision: revision },
      }
      expect(campaignStart(waiting, live).disabled).toBe(true)
      expect(workerSummary(waiting, true)).toBe(revision === 9
        ? 'Aguardando Monitor desta campanha'
        : 'Aguardando Monitor · rev 9')
    }
  })
  it('keeps Start disabled while the controller is applying a start and re-enables it after a failed worker', () => {
    const warming = {
      ...completed, paperEntries: true, factory: { state: 'starting' }, executor: { state: 'warming' },
      admission: { state: 'warming' },
    }
    expect(campaignStart(warming, paper).disabled).toBe(true)
    expect(campaignStart({ ...warming, factory: { state: 'error' } }, paper).disabled).toBe(false)
    expect(campaignStart({ ...completed, intent: 'pause', paperEntries: true }, paper).disabled).toBe(false)
    expect(campaignStart({ ...completed, intent: 'pause' }, paper)).toMatchObject({
      disabled: true, detail: expect.stringContaining('conta live'),
    })
  })
  it('does not start against stale reads, unknown service state or a different account or authorization', () => {
    const stopped: WorkerControl = { ...completed, liveService: { state: 'failed' } }
    for (const next of [
      { ...live, readError: 'unavailable' },
      { ...live, status: { ...live.status, liveError: 'cached' } },
      { ...live, account: undefined },
      { ...live, account: { ...account, id: 'other' } },
      { ...live, account: { ...account, campaignId: 'different' } },
      { ...live, account: { ...account, mode: 'draining' as const } },
    ]) expect(campaignStart(stopped, next)).toMatchObject({ disabled: true })
    for (const state of ['activating', 'deactivating', 'unknown', 'missing'] as const)
      expect(campaignStart({ ...completed, liveService: { state } }, live).disabled).toBe(true)
    const shared = {
      ...live,
      status: { ...live.status, live: { ...live.status.live, accounts: [account, { ...account, id: 'other' }] } },
    }
    expect(campaignStart(stopped, shared)).toMatchObject({
      disabled: true, detail: expect.stringContaining('compartilha este executor'),
    })
  })
  it('shows authorization is pending when the service is running for an observing account', () => {
    const observe = { ...live, account: { ...account, mode: 'observe' as const, campaignId: null } }
    expect(campaignStart(completed, observe)).toMatchObject({
      disabled: true, detail: expect.stringMatching(/Autorize entradas live/),
    })
    expect(campaignStart({ ...completed, liveService: { state: 'inactive' } }, observe)).toMatchObject({
      disabled: false, detail: expect.stringMatching(/Autorização live pendente/),
    })
    expect(campaignStart({ ...completed, paperEntries: true }, observe).disabled).toBe(true)
  })
  it('allows the registered account to start with an archived draining account in the shared ledger', () => {
    const stopped = { ...completed, liveService: { state: 'inactive' } } as const
    const archived = { ...account, id: 'removed', registered: false, mode: 'draining' as const }
    const feed = { ...live, status: { ...live.status, live: { ...live.status.live, accounts: [account, archived] } } }
    expect(campaignStart(stopped, feed).disabled).toBe(false)
    expect(campaignStart(stopped, { ...feed, account: archived,
      view: { ...feed.view, accountId: archived.id } }).disabled).toBe(true)
  })
  it('starts the isolated Bybit executor while a BingX account is live', () => {
    const bybit = { ...account, id: 'bybit-desk', venue: 'bybit', workerScope: 'dedicated' } as const
    const feed = { ...live, account: bybit, view: { venue: bybit.venue, accountId: bybit.id },
      status: { ...live.status, live: { ...live.status.live, accounts: [account, bybit] } } }
    const stopped = { ...completed, liveService: { state: 'inactive' } } as const
    expect(campaignStart(stopped, feed)).toMatchObject({ disabled: false, target: {
      venue: 'bybit', accountId: bybit.id, environment: 'mainnet',
    } })
    expect(campaignStart(stopped, { ...live, status: feed.status }).disabled).toBe(false)
  })
})
