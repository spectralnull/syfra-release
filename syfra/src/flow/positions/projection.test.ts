import { describe, expect, it } from 'vitest'
import { normalizePortfolio } from '../../strategies/data/portfolio'
import type { PaperFeed } from '../../strategies/data/usePaperPortfolio'
import type { ExecutionFeed } from '../../execution/useExecution'
import type { LiveLogicalPosition, LivePosition } from '../../execution/contracts'
import { beginObservation, observePositions } from './observation'
import { projectPositions } from './projection'

const start = Date.UTC(2026, 10, 28, 12)
const end = start + 60_000
const subject = {
  symbol: 'BTCUSDT',
  side: 'long',
  quantity: '1',
  strategy_id: 'wick',
  campaign_id: 'cycle',
}
const open = {
  ...subject,
  opened_ms: start,
  entry_price: 40,
  mark_price: 43,
  mark_at_ms: start + 20,
  exit_ms: end,
  unrealized_pnl_usdt: 2.5,
}
const fill = { ...subject, at_ms: start, action: 'open', price: 40, receipt_id: 's1' }

function paper(
  positions: unknown[],
  trades: unknown[],
  fills: unknown[],
  wallet = 'desk',
): PaperFeed {
  return {
    error: null,
    loading: false,
    portfolio: normalizePortfolio(
      {
        mode: 'paper',
        wallet_id: wallet,
        status: 'running',
        campaign_id: 'cycle',
        rule_version: 'sweep.v5',
        heartbeat_at: new Date(end).toISOString(),
        positions,
        trades,
        fills,
        observations: [],
        errors: [],
      },
      end,
    ),
  }
}
const e = {
  view: { venue: 'paper', accountId: '' },
  status: { paper: { activeWalletId: 'desk' } },
  readError: '',
} as ExecutionFeed

describe('operational position projection', () => {
  it('reports delayed funding without making current exposure stale or concealing a real failure', () => {
    const at = Date.now() - 1000
    const raw = { view: { venue: 'bingx', accountId: 'desk' }, status: { live: {} },
      liveStale: false, snapshotStale: false,
      account: { id: 'desk', venue: 'bingx', connected: true, positionCloseSupported: true,
        positionSnapshotMs: at, positions: [], positionField: { records: [], events: [], divergent: false },
        fundingPendingSymbols: ['BTC-USDT'] } } as unknown as ExecutionFeed
    const source = paper([], [], [])
    const visible = projectPositions(raw, source)
    expect(visible).toMatchObject({ sync: 'ready', asOf: at, currentPositionSnapshot: true })
    expect(visible.message).toContain('Funding pendente · BTC-USDT')
    expect(projectPositions({ ...raw, readError: 'offline' }, source)).toMatchObject({ sync: 'stale', message: 'offline' })
    expect(projectPositions({ ...raw, snapshotStale: true }, source).sync).toBe('stale')
  })

  it('distinguishes an isolated archive error from stale exposure without enabling actions or replay', () => {
    const at = Date.now() - 1000
    const source = paper([], [], [])
    const archive = { symbol: 'BTC-USDT', reason: 'BingX GET /openApi/swap/v2/user/income: API code 109400 (invalid timestamp parameter)' }
    const raw = { view: { venue: 'bingx', accountId: 'desk' }, status: { live: {} },
      liveStale: false, snapshotStale: false,
      account: { id: 'desk', venue: 'bingx', connected: true, positionCloseSupported: true,
        positionSnapshotMs: at, positions: [], positionField: { records: [], events: [], divergent: false },
        historyBackfillIssue: archive } } as unknown as ExecutionFeed
    const pending = projectPositions(raw, source)
    expect(pending).toMatchObject({ sync: 'stale', historyOnly: true, asOf: at, currentPositionSnapshot: true })
    expect(pending.message).toContain('Histórico de BTC-USDT pendente')
    expect(pending.message).toContain(archive.reason)
    const initial = beginObservation(pending)
    expect(initial.baseline).toBeNull()
    const account = raw.account!
    for (const update of [{ readError: 'offline' }, { snapshotStale: true }, { liveStale: true },
      { account: { ...account, positionSnapshotMs: at - 130000 } },
      { account: { ...account, positionField: { ...account.positionField!, divergent: true } } }]) {
      const unavailable = observePositions(initial, projectPositions({ ...raw, ...update }, source))
      expect(unavailable.projection.historyOnly).toBe(false)
      expect(unavailable.projection.message).not.toContain('Posições atualizadas')
    }
    const ok = projectPositions({ ...raw, account: { ...account, historyBackfillIssue: null } }, source)
    expect(observePositions(initial, ok)).toMatchObject({ closes: [], projection: { sync: 'ready', message: null } })
  })

  it('uses simulated entry margin and fixed sweep levels for a paper position', () => {
    const projection = projectPositions(e, paper([{
      ...open, margin_usdt: 4, leverage: 10, stop_price: 38, target_price: 52, exit_ms: null,
    }], [], []))
    expect(projection.positions[0]).toMatchObject({
      margin: 4, leverage: 10, plannedStop: 38, plannedTarget: 52, roiPct: 62.5,
      initialRisk: 2, currentR: 1.5, scheduledExitAt: null,
    })
  })
  it('selects only the chosen wallet and associates actual opening and closing fills to one lifetime', () => {
    const current = projectPositions(e, paper([open], [], [fill, fill]))
    expect(current.positions[0]).toMatchObject({
      status: 'open',
      strategyVersion: 'sweep.v5', origin: 'monitor',
      receiptId: 's1',
      paperOpenedMs: start,
      unrealizedPnl: 2.5,
      notional: 43,
      roiPct: null,
      initialRisk: null,
      scheduledExitAt: end,
      markedAt: start + 20,
    })
    expect(current.events.map((x) => x.kind)).toEqual(['open'])
    const trade = {
      ...subject,
      opened_ms: start,
      closed_at: new Date(end).toISOString(),
      funding_pending: true,
      pnl: null,
      fees_usdt: 0.6,
      net_before_funding: 4.4,
    }
    const exit = { ...fill, action: 'close', at_ms: end + 234, reason: 'time_exit' }
    const closed = projectPositions(
      e,
      paper([], [trade], [exit, { ...exit, action: 'funding' }, fill]),
    )
    expect(closed.positions[0]).toMatchObject({
      id: current.positions[0].id,
      status: 'closed',
      netPnl: null,
      realizedPnl: 5,
      closeReason: 'time_exit',
      closedAt: end + 234,
      fees: 0.6,
    })
    expect(closed.events.map((x) => x.kind)).toEqual(['open', 'close'])
    expect(closed.asOf).toBe(end + 234)
    expect(projectPositions(e, paper([open], [], [fill], 'other'))).toMatchObject({
      sync: 'disconnected',
      positions: [],
      events: [],
    })
  })

  it('keeps a trade close reason when the last fill is smaller than the total position', () => {
    const trade = { ...subject, opened_ms: start, closed_at: end, exit_reason: 'manual_close' }
    const partial = { ...fill, quantity: '0.5', action: 'close', at_ms: end, reason: 'manual_close' }
    const closed = projectPositions(e, paper([], [trade], [partial]))
    expect(closed.positions[0]).toMatchObject({ status: 'closed', closeReason: 'manual_close' })
  })

  it('accepts the updated ledger after a manual close while the Monitor heartbeat is stale', () => {
    const before = beginObservation(projectPositions(e, paper([open], [], [])))
    const at = end + 150_000
    const trade = { ...subject, opened_ms: start, closed_at: at, exit_reason: 'manual_close' }
    const snapshot = normalizePortfolio({
      mode: 'paper', wallet_id: 'desk', heartbeat_at: end, manual_close_at_ms: at, positions: [], trades: [trade],
    }, at)
    const after = observePositions(before, projectPositions(e, { portfolio: snapshot, loading: false, error: null }))
    expect(after.projection).toMatchObject({ sync: 'stale', asOf: at, positions: [{ status: 'closed' }] })
  })

  it('keeps logical identities separate and requires matching direction, quantity and fill provenance', () => {
    const snap = paper(
      [open, { ...open, strategy_id: 'B' }, { ...open, side: 'short' }],
      [],
      [{ ...fill, quantity: '0.05' }, { ...fill, action: 'close' }, fill],
    )
    const field = projectPositions(e, snap)
    expect(new Set(field.positions.map((p) => p.id)).size).toBe(3)
    expect(field.events).toHaveLength(1)
    expect(field.events[0].positionId).toBe(field.positions[0].id)
    expect(projectPositions(e, paper([], [], [fill])).events).toEqual([])
  })

  it('treats an unattributed venue balance as net exposure and never uses paper or order status as a fill', () => {
    const source = paper([open], [], [fill])
    const account = {
      id: 'acct',
      venue: 'bingx',
      environment: 'vst',
      alias: 'Desk',
      accountTag: 'binding',
      connected: true,
      lastReconciledMs: end,
      orders: [{ status: 'filled' }],
      fills: [{ id: 'unlinked' }],
      positions: [
        {
          symbol: 'BTC-USDT',
          side: 'long',
          quantity: '2',
          markPrice: '10',
          strategyId: 'ambiguous',
        },
      ],
    }
    const raw = {
      ...e,
      view: { venue: 'bingx', accountId: 'acct' },
      account,
      status: { live: {} },
      liveStale: false,
    } as unknown as ExecutionFeed
    const result = projectPositions(raw, source)
    expect(result).toMatchObject({
      closedAvailable: false,
      sync: 'ready',
      events: [],
      positions: [{ kind: 'exchange', origin: 'unknown', strategyId: null, quantity: 2 }],
    })
    expect(projectPositions({ ...raw, account: undefined }, source)).toMatchObject({
      sync: 'disconnected',
      positions: [],
    })
    expect(projectPositions({ ...raw, snapshotStale: true }, source)).toMatchObject({ sync: 'stale' })

    const selected = raw.account!
    const linked = {
      ...selected,
      positionField: {
        divergent: false,
        records: [
          {
            entryId: 'entry-1', origin: 'manual' as const,
            strategyId: 'sweep',
            campaignId: 'campaign',
            receiptId: 'receipt',
            symbol: 'BTC-USDT',
            side: 'long' as const,
            quantity: '2',
            openedAt: start,
            closedAt: null,
            exitDueMs: end + 60_000,
            entryPrice: '8',
            exitPrice: null,
            markPrice: '10',
            fees: '0.002',
            realizedPnl: null,
            unrealizedPnl: '4',
            orderIds: ['order-1'],
            fillIds: ['native-fill'],
          },
        ],
        events: [
          {
            entryId: 'entry-1',
            symbol: 'BTC-USDT',
            fillId: 'native-fill',
            time: start,
            kind: 'open' as const,
          },
        ],
      },
    }
    const projected = projectPositions({ ...raw, account: linked }, source)
    expect(projected.positions).toHaveLength(1)
    expect(projected.positions[0].origin).toBe('manual')
    const external = { ...selected, positions: selected.positions.map((p) => ({ ...p, origin: 'external' as const })) }
    expect(projectPositions({ ...raw, account: external }, source).positions[0].origin).toBe('external')
    expect(projected.positions[0]).toMatchObject({
      kind: 'strategy',
      nativeId: 'entry-1',
      markedAt: null,
      scheduledExitAt: end + 60_000,
      fees: 0.002,
    })
    expect(projected.events[0].positionId).toBe(projected.positions[0].id)
    const closed = projectPositions({ ...raw, account: { ...linked, positions: [], positionField: {
      ...linked.positionField, records: [{ ...linked.positionField.records[0], closedAt: end, closeOrigin: 'external' }],
    } } }, source)
    expect(closed.positions[0]).toMatchObject({ origin: 'manual', status: 'closed', closeReason: 'Closed on exchange' })
    expect(
      projectPositions({ ...raw, account: { ...linked, environment: 'mainnet' } }, source).scope,
    ).not.toBe(projected.scope)
  })

  it('reports the latest account fill independently of position attribution and selection', () => {
    const source = paper([], [], [])
    const btc = {
      id: 'fill-btc', orderId: 'exchange-btc', symbol: 'BTC-USDT', time: start, side: 'sell',
      qty: '0.0016', price: '58242.9', fee: '0.01', feeAsset: 'USDT', pnl: '0', origin: 'external',
    }
    const eth = { ...btc, id: 'fill-eth', orderId: 'exchange-eth', symbol: 'ETH-USDT', time: end }
    const feed = {
      ...e, view: { venue: 'bingx', accountId: 'desk' },
      account: {
        id: 'desk', venue: 'bingx', environment: 'vst', connected: true, fills: [btc, eth],
        positions: [{ symbol: btc.symbol, side: 'short', quantity: btc.qty, origin: 'external' }],
      },
    } as unknown as ExecutionFeed
    const result = projectPositions(feed, source)
    expect(result.latestAccountFill).toEqual(eth)
    expect(result.positions[0]).toMatchObject({ kind: 'exchange', orderIds: [], fillIds: [] })
    expect(result.events).toEqual([])
    expect(projectPositions({ ...feed, view: { venue: 'bingx', accountId: 'other' } }, source)
      .latestAccountFill).toBeUndefined()
  })

  const net: LivePosition = {
    symbol: 'BTC-USDT', side: 'short', quantity: '3', markPrice: '40',
    leverage: '10', initialMargin: '12', unrealizedPnl: '9', origin: 'shared',
  }
  const campaignLot: LiveLogicalPosition = {
    entryId: 'entry-a', symbol: net.symbol, side: 'short', origin: 'monitor',
    strategyId: 'BTCUSDT:wick_sweep_t16', campaignId: 'mining', receiptId: 'signal',
    openedAt: start, closedAt: null, quantity: '2', markPrice: net.markPrice,
    entryPrice: '41', exitPrice: null, fees: null, realizedPnl: null,
    fillIds: ['fillA'], orderIds: ['orderA'], closeRef: 'close-a',
  }
  const manualLot: LiveLogicalPosition = {
    ...campaignLot, entryId: 'entry-b', quantity: '1', strategyId: 'manual', campaignId: 'manual',
    origin: 'manual', manualEntryId: 'entry-b', receiptId: 'manual:ticket', closeRef: 'close-b',
    fillIds: ['fillB'], orderIds: ['orderB'],
  }
  function liveField(records: LiveLogicalPosition[], positions: LivePosition[], venue = 'bingx',
    environment = 'mainnet', accountId = 'desk') {
    return projectPositions({
      ...e, view: { venue, accountId },
      account: { id: accountId, venue, environment, positions, connected: true, lastReconciledMs: end,
        positionField: { divergent: false, records, events: [] } },
    } as unknown as ExecutionFeed, paper([], [], []))
  }

  it('keeps each fill-linked manual and Monitor lot once without allocating account totals to either', () => {
    const book = liveField([campaignLot, manualLot], [net])
    expect(book.portfolioOpenPnl).toBe(9)
    expect(liveField([campaignLot, manualLot], [{ ...net, unrealizedPnl: null }]).portfolioOpenPnl).toBeNull()
    const linked = book.positions
    expect(linked).toHaveLength(2)
    expect(linked[0]).toMatchObject({ origin: 'monitor', strategyName: 'wick sweep t16', strategyId: campaignLot.strategyId,
      sharedExposure: true, notional: 80, quantity: 2, margin: null, unrealizedPnl: null, roiPct: null, closeRef: 'close-a' })
    expect(linked[1]).toMatchObject({ origin: 'manual', sharedExposure: true, notional: 40, quantity: 1,
      margin: null, unrealizedPnl: null, roiPct: null, closeRef: 'close-b' })
    const [a, b] = linked.map(p => p.id)
    expect(a).not.toBe(b)
    // Reordering and aggregate PnL updates cannot transfer either selection.
    expect(liveField([manualLot, campaignLot], [{ ...net, unrealizedPnl: '45' }]).positions.map(p => p.id)).toEqual([b, a])
    expect(liveField([], [net]).positions).toMatchObject([{ origin: 'shared', kind: 'exchange',
      sharedExposure: true, quantity: 3, notional: 120, roiPct: 75 }])
    expect(liveField([], [{ ...net, origin: 'unknown' }]).positions[0].origin).toBe('unknown')
  })

  it('shows the planned stop and the fill-derived target only on their Monitor lot', () => {
    const levels = { plannedStop: '36', plannedTarget: '52' }
    const positions = liveField([{ ...campaignLot, ...levels }, { ...manualLot, ...levels }], [net]).positions
    expect(positions[0]).toMatchObject({ origin: 'monitor', plannedStop: 36, plannedTarget: 52 })
    expect(positions[1]).toMatchObject({ origin: 'manual', plannedStop: null, plannedTarget: null })
    expect(liveField([], [net]).positions[0]).toMatchObject({ plannedStop: null, plannedTarget: null })
    expect(liveField([{ ...campaignLot, plannedStop: '36' }], [net]).positions[0].plannedTarget).toBeNull()
  })

  it('scopes identity to account, environment and exchange and computes ROI only on attributable positive margin', () => {
    const lot = { ...campaignLot, quantity: '3', unrealizedPnl: '-3', margin: '12',
      strategyName: 'Monitor A', notional: '-120' }
    const single = { ...net, origin: 'monitor' as const }
    const position = liveField([lot], [single]).positions[0]
    expect(position).toMatchObject({ strategyName: 'Monitor A', roiPct: -25, notional: 120, sharedExposure: false })
    for (const [venue, environment, account] of [['bybit','mainnet','desk'],['bingx','vst','desk'],['bingx','mainnet','other']]) {
      expect(liveField([lot], [single], venue, environment, account).positions[0].id).not.toBe(position.id)
    }
    for (const margin of ['0', '-5', null]) {
      expect(liveField([{ ...lot, margin }], [single]).positions[0].roiPct).toBeNull()
    }
    expect(liveField([{ ...lot, unrealizedPnl: null }], [single]).positions[0].roiPct).toBeNull()
    expect(liveField([{ ...lot, unrealizedPnl: '0' }], [single]).positions[0]).toMatchObject({ roiPct: 0, notional: 120, id: position.id })
    const external = (version: string) => liveField([], [{ ...net, origin: 'external', positionVersion: version }], 'bybit').positions[0]
    expect(external('seq-9').id).toBe(external('seq-10').id)
    expect(external('open-100').id).not.toBe(external('open-200').id)
  })
})
