import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { beginObservation, observePositions } from '../flow/positions/observation'
import { Positions } from '../flow/positions/Positions'
import { projectPositions } from '../flow/positions/projection'
import { normalizePortfolio } from '../strategies/data/portfolio'
import { FlowPanel } from './FlowPanel'
import { accountFreshness, accountSnapshotCurrent } from './accountFreshness'
import { canReviewChase } from './ChaseOrder'
import { ExecutionSettings } from './ExecutionSettings'
import type { LiveAccount, LiveLogicalPosition } from './contracts'
import type { ExecutionTab } from './tabs'
import type { ExecutionFeed } from './useExecution'

const paper = {
  loading: false,
  error: null,
  portfolio: normalizePortfolio({
    mode: 'paper',
    wallet_id: 'test-wallet',
    positions: [{ symbol: 'PAPER-POSITION', side: 'long', quantity: '0.25', opened_ms: 10000 }],
    orders: [
      { order_id: 'paper-gtc-42', strategy_id: 'sweep', symbol: 'PAPER-LIMIT', side: 'short',
        purpose: 'entry', mode: 'limit_gtc', status: 'open', limit_price: '13.25', quantity: '1' },
      { order_id: 'target-42', symbol: 'PAPER-LIMIT', purpose: 'target', mode: 'chase_once',
        status: 'suspended', reason: 'stop_triggered', amendments: 1 },
    ],
    fills: [
      { symbol: 'PAPER-FILL', action: 'open' },
      { symbol: 'FUNDING-POSTING', action: 'funding' },
    ],
    observations: [
      { symbol: 'SIGNAL-ONLY', strategy_id: 'sweep', campaign_id: 'test', time: 10_000, side: 'long' },
    ],
    trades: [{ symbol: 'FINISHED-TRADE', opened_ms: 10_000, closed_at: 20_000, pnl: '2.31' }],
  }),
}

function render(tab: ExecutionTab | 'positions', execution: Partial<ExecutionFeed>) {
  const feed = execution as ExecutionFeed
  if (tab === 'positions')
    return renderToStaticMarkup(
      <Positions
        execution={feed}
        projection={projectPositions(feed, paper)}
        onSettings={() => {}}
        refreshPaper={() => {}}
      />,
    )
  return renderToStaticMarkup(
    <FlowPanel tab={tab} onTabChange={() => {}} execution={feed} paper={paper} onSettings={() => {}} />,
  )
}

describe('Flow account ledgers', () => {
  it.each([
    ['unattributed-open-order', 'Unattributed open order on this account.', 'sem vínculo confirmado'],
    ['order-pending-reconciliation', 'Order pending reconciliation. New entries suspended.', 'confirmação de uma ordem'],
  ] as const)('keeps a fresh snapshot visible and blocks entry Chase during %s', (entryHold, error, reason) => {
    const now = 1_000_000
    const account: LiveAccount = {
      id: 'desk', alias: 'Desk', venue: 'bingx', environment: 'vst', accountTag: 'desk-tag', mode: 'live',
      connected: true, lastReconciledMs: now - 300_000, positionSnapshotMs: now - 1000,
      entryHold, error,
      manualChaseSupported: true, equity: '100', available: '90', realizedPnl: null, unrealizedPnl: '-0.5',
      policy: null, lastSignalMs: null, positions: [], orders: [], activity: [], funding: [], fills: [],
    }
    const liveStale = accountFreshness(now, account, now) !== 'current'
    const snapshotStale = !accountSnapshotCurrent(now, account, now)
    const feed = {
      account, liveStale, snapshotStale, view: { venue: 'bingx', accountId: account.id },
      status: { paper: null, live: { accounts: [account], workerHeartbeatMs: now, revision: 1, signalVenue: 'bybit' } },
    } as ExecutionFeed
    expect(liveStale).toBe(true)
    expect(snapshotStale).toBe(false)
    expect(canReviewChase(account, 'open', feed)).toBe(false)
    expect(render('Activity', feed)).toContain('Novas entradas suspensas.')
    expect(render('Activity', feed)).toContain(reason)
    const pendingEntry = { symbol: 'ZRO-USDT', clientId: 'sf' + '0'.repeat(32), eligibleAtMs: now - 1000 }
    const recovering = { ...feed, account: { ...account, pendingEntry } }
    if (entryHold === 'order-pending-reconciliation') {
      expect(render('Activity', recovering)).toContain('Reconciliar entrada · ZRO-USDT')
      expect(render('Orders', recovering)).toContain('Consultar BingX e reconciliar')
      expect(render('Activity', { ...recovering, view: { venue: 'bingx', accountId: 'other' } })).not.toContain('Reconciliar entrada')
      expect(render('Activity', { ...feed, account: { ...account, pendingEntry: { ...pendingEntry, eligibleAtMs: now } } }))
        .toContain('Aguardando vencimento')
    } else expect(render('Activity', recovering)).not.toContain('Reconciliar entrada')
    const projection = projectPositions(feed, paper)
    expect(projection).toMatchObject({ sync: 'ready', asOf: account.positionSnapshotMs, message: expect.stringContaining('Novas entradas suspensas.') })
    expect(accountSnapshotCurrent(now - 46_000, account, now)).toBe(false)
    expect(accountSnapshotCurrent(now, { ...account, positionSnapshotMs: now - 121_000 }, now)).toBe(false)
    expect(accountSnapshotCurrent(now, { ...account, positionSnapshotMs: null }, now)).toBe(false)
    expect(accountSnapshotCurrent(now, { ...account, entryHold: null, error: 'Venue read failed.' }, now)).toBe(false)
    expect(render('positions', { ...feed, snapshotStale: true })).toContain('STALE')
  })
  it('updates exposure and balance while BingX fill history is pending', () => {
    const now = 1_000_000
    const btc = { symbol: 'BTC-USDT', origin: 'external' as const, side: 'long', quantity: '0.002',
      markPrice: '60000', leverage: '5', unrealizedPnl: '3' }
    const before: LiveAccount = {
      id: 'desk', alias: 'Desk', venue: 'bingx', environment: 'mainnet', accountTag: 'desk-tag', mode: 'live',
      connected: true, lastReconciledMs: now - 1000, positionSnapshotMs: now - 1000,
      positionCloseSupported: true, manualChaseSupported: true,
      equity: '100', available: '80', realizedPnl: null, unrealizedPnl: '3',
      policy: null, lastSignalMs: null, error: null, positions: [btc, { ...btc, symbol: 'BEAM-USDT' }],
      orders: [], activity: [], funding: [], fills: [],
    }
    const account: LiveAccount = {
      ...before, entryHold: 'fill-history-pending', error: 'BingX fill history unavailable.',
      positionSnapshotMs: now, positionCloseSupported: false, equity: '101.55', available: '91.55',
      positions: [btc], positionField: { records: [], events: [], divergent: true },
      historyBackfillIssue: { symbol: 'BEAM-USDT', reason: 'Fill history temporarily unavailable.' },
    }
    const feed: ExecutionFeed = {
      account, accounts: [account], activeAccounts: [], view: { venue: 'bingx', accountId: account.id },
      status: { paper: null, live: { accounts: [account], workerHeartbeatMs: now, revision: 1, signalVenue: 'bybit' } },
      liveStale: accountFreshness(now, account, now) !== 'current',
      snapshotStale: !accountSnapshotCurrent(now, account, now),
      readError: '', message: '', busy: false, select: () => {},
      submit: async () => false, submitManual: async () => false, submitPaperClose: async () => false,
      submitNetClose: async () => 'rejected',
      refresh: async () => {}, poll: () => () => {},
    }
    expect(feed.liveStale).toBe(true)
    expect(feed.snapshotStale).toBe(false)
    expect(accountSnapshotCurrent(now, { ...account, positionSnapshotMs: null }, now)).toBe(false)
    expect(accountSnapshotCurrent(now + 121_000, account, now + 121_000)).toBe(false)
    expect(canReviewChase(account, 'open', feed)).toBe(false)
    expect(canReviewChase(account, 'close', feed)).toBe(false)
    const snapshot = projectPositions(feed, paper)
    const prior = beginObservation(projectPositions({ ...feed, account: before, liveStale: false }, paper))
    const observed = observePositions(prior, snapshot)
    expect(observed.projection).toMatchObject({ sync: 'ready', asOf: now, currentPositionSnapshot: false })
    expect(observed.projection.positions.map(row => [row.symbol, row.status])).toEqual([['BTC-USDT', 'open']])
    expect(observed.closes).toEqual([])
    const warning = 'Histórico de execuções da BingX em conciliação.'
    const positions = render('positions', feed)
    expect(positions).toContain(warning)
    expect(positions).not.toMatch(/STALE|Fechar posição|atualização do executor/)
    expect(render('Activity', feed)).not.toContain('last known')
    expect(render('positions', { ...feed, readError: 'Execution status unavailable.' })).toContain('Execution status unavailable.')
    const settings = renderToStaticMarkup(<ExecutionSettings execution={feed} onResearch={() => {}} />)
    expect(settings).toContain(warning)
    expect(settings).toContain('101.55')
    expect(settings).toContain('91.55')
  })
  it('offers reduction only for an open manual entry attributed to its native fills', () => {
    const entry: LiveLogicalPosition = {
      entryId: 'client', manualEntryId: 'client', origin: 'manual', symbol: 'BTC-USDT', side: 'short',
      strategyId: 'manual', campaignId: 'manual', receiptId: 'manual:ticket', quantity: '0.0016',
      openedAt: 1000, closedAt: null, entryPrice: '58300', exitPrice: null, fees: '0', realizedPnl: '0',
      orderIds: ['venue-order'], fillIds: ['fill'],
    }
    function withRecord(record?: LiveLogicalPosition) {
      const account: LiveAccount = { id: 'desk', alias: 'Desk', venue: 'bingx', environment: 'vst', accountTag: 'tag',
        lastReconciledMs: 3000, connected: true, manualTicketSupported: true,
        mode: 'observe', equity: '100', available: '90', realizedPnl: null, unrealizedPnl: null,
        lastSignalMs: null, policy: null, error: null, orders: [], activity: [], funding: [], fills: [],
        positions: [{ symbol: 'BTC-USDT', origin: 'external', side: 'short', quantity: '0.0016',
          markPrice: null, leverage: null, unrealizedPnl: null }],
        positionField: { records: record ? [record] : [], events: [], divergent: false },
      }
      return render('positions', { view: { venue: 'bingx', accountId: 'desk' }, account })
    }
    expect(withRecord(entry)).toContain('Reduzir posição')
    for (const record of [undefined, { ...entry, origin: 'monitor' as const }, { ...entry, closedAt: 2000 },
      { ...entry, manualEntryId: null }]) {
      expect(withRecord(record)).not.toContain('Reduzir posição')
    }
    expect(withRecord(entry)).not.toContain('Manual trading')
  })
  it('binds market and limit closes to the current uniquely identified external position', () => {
    const account: LiveAccount = { id: 'desk', alias: 'Desk', venue: 'bingx', environment: 'vst', accountTag: 'tag',
      lastReconciledMs: Date.now(), positionSnapshotMs: Date.now(), positionCloseSupported: true, connected: true,
      mode: 'observe', equity: '10', available: '7', realizedPnl: null, unrealizedPnl: null, lastSignalMs: null,
      policy: null, error: null, orders: [], activity: [], funding: [], fills: [],
      positions: [{ symbol: 'BTC-USDT', origin: 'external', side: 'short', quantity: '0.0016', positionId: 'exchange',
        closeRef: 'f'.repeat(64), markPrice: '58242.9', leverage: '10', unrealizedPnl: '0' }] }
    const view = { venue: 'bingx', accountId: 'desk' } as const
    const page = render('positions', { account, view })
    expect(page).toContain('Fechar posição')
    expect(page).not.toContain('Fechar todas as posições')
    expect(page).toContain('Limite · GTC')
    expect(page).toContain('Mercado')
    expect(page).toContain('value="0.0016"')
    const absent = render('positions', { account: { ...account, positions: [{ ...account.positions[0], closeRef: null }] }, view })
    expect(absent).not.toContain('Fechar posição')
    const held = render('positions', { account: {
      ...account, positions: [{ ...account.positions[0], closeRef: null }], entryHold: 'unattributed-open-order',
      unattributedOpenOrders: [{ symbol: 'BTC-USDT', side: 'buy', status: 'open', orderId: 'venue-order', quantity: '0.0016', filledQty: '0' }],
    }, view, liveStale: true, snapshotStale: false })
    expect(held).toContain('Há uma ordem sem vínculo confirmado neste contrato.')
    expect(held).not.toContain('Fechar posição')
    expect(render('positions', { account, view: { venue: 'bybit', accountId: 'desk' } })).not.toContain('Fechar posição')
  })
  it('keeps paper positions, fills and funding distinct and does not infer orders', () => {
    const execution: Partial<ExecutionFeed> = { view: { venue: 'paper', accountId: '' } }
    const positions = render('positions', execution)
    expect(positions).toContain('test-wallet')
    expect(positions).toContain('PAPER-POSITION')
    expect(positions).not.toMatch(/View demo|Account details/)
    expect(positions).toContain('aria-label="Position constellation"')
    expect(positions).not.toMatch(/PORTFOLIO|SELECTED|constellation motion|Visual ROI thresholds|ef-toolbar/)
    expect(positions).toContain('aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Home End Enter Escape"')
    expect(positions).toMatch(/<canvas\b/)
    const fills = render('Fills', execution)
    expect(fills).toContain('PAPER-FILL')
    expect(fills).not.toContain('FUNDING-POSTING')
    const orders = render('Orders', execution)
    expect(orders).toContain('aria-pressed="true">Orders')
    expect(orders).toContain('paper-gtc-42')
    expect(orders).toContain('entry · Limit Order (GTC) · open')
    expect(orders).toContain('target · Chase Order único · Suspensa pelo stop')
    expect(orders).toContain('stop_triggered')
    expect(orders).toContain('Reajustes')
    expect(orders).toContain('13.25 USDT')
    expect(orders).not.toContain('PAPER-FILL')
    const activity = render('Activity', execution)
    expect(activity).toContain('aria-pressed="true">Activity')
    expect(activity).toContain('paper-gtc-42')
    expect(activity).toContain('PAPER-FILL')
    expect(activity).not.toContain('SIGNAL-ONLY')
    expect(activity).not.toContain('FUNDING-POSTING')
    expect(activity).toContain('<summary>Closed trades · 1</summary>')
    expect(activity).toContain('FINISHED-TRADE')
    expect(activity).toContain('2.31 USDT')
  })

  it('enables both close controls for the selected paper wallet with open positions', () => {
    const execution: Partial<ExecutionFeed> = {
      view: { venue: 'paper', accountId: '' },
      status: { paper: { revision: 3, activeWalletId: 'test-wallet',
        wallets: [{ id: 'test-wallet', positions: 1, initialCapitalUsdt: '1000', cashUsdt: '975' }] }, live: null },
    }
    const page = render('positions', execution)
    expect(page).toMatch(/class="st-action pos-paper-close">Fechar todas as posições/)
    expect(page).toMatch(/class="st-action pos-paper-close">Fechar posição/)
    const failed = render('positions', { ...execution, readError: 'Execution status unavailable.' })
    expect(failed).toMatch(/class="st-action pos-paper-close" disabled="">Fechar todas as posições/)
    expect(failed).toMatch(/class="st-action pos-paper-close" disabled="">Fechar posição/)
  })

  it.each(['bybit', 'bingx'] as const)('shows the selected %s account orders in Executions', (venue) => {
    const account: LiveAccount = {
      id: 'selected',
      alias: 'Selected live account',
      venue,
      environment: 'mainnet',
      mode: 'observe',
      connected: true,
      equity: null,
      available: null,
      realizedPnl: null,
      unrealizedPnl: null,
      accountTag: null,
      lastReconciledMs: 10000,
      lastSignalMs: null,
      error: null,
      policy: null,
      positions: [],
      orders: [{
        symbol: 'BTCUSDT', origin: 'manual', clientId: 'live-client-id', orderId: 'venue-order-id',
        timeInForce: 'GTC', status: 'filled', side: 'buy', quantity: '0.1', filledQty: '0.1',
        strategyId: 'strategy', receiptId: 'receipt', exitDueMs: null, purpose: 'entry',
      }],
      fills: [{ id: 'venue-fill', origin: 'monitor', orderId: 'filled-order', symbol: 'BTCUSDT',
        side: 'buy', qty: '1', price: '1', fee: null, feeAsset: null, pnl: null, time: 10 }],
      funding: [],
      activity: [{
        time: 10000, symbol: 'BTCUSDT', reason: 'entry dispatched', strategyId: 'strategy',
        receiptId: 'receipt', spreadBps: '6.16000001',
      }],
    }
    const execution = { view: { venue, accountId: account.id }, account }
    const orders = render('Orders', execution)
    expect(orders).toContain('Live executions views')
    expect(orders).toContain('aria-pressed="true">Orders')
    expect(orders).toContain('Selected live account')
    expect(orders).toContain('BTCUSDT')
    expect(orders).toContain('live-client-id')
    expect(orders).toContain('Manual')
    expect(orders).toContain('GTC')
    expect(render('Fills', execution)).toContain('Monitor')
    expect(orders).toContain('venue-order-id')
    expect(orders).not.toContain('PAPER-FILL')
    const activity = render('Activity', execution)
    if (venue === 'bybit') {
      const observation = { ...account.activity[0], reason: 'Hypothetical market entry', hypothetical: true,
        quantity: '0.001', limitPrice: null }
      const market = render('Activity', { ...execution, account: { ...account, activity: [observation] } })
      expect(market).toContain('Hypothetical market entry')
      expect(market).toContain('Estimated quantity')
      expect(market).not.toContain('Limit price')
      const mixed = render('Activity', { ...execution, account: { ...account, activity: [
        observation, { ...observation, reason: 'Hypothetical IOC entry', limitPrice: '100' },
      ] } })
      expect(mixed).toContain('Limit price')
      expect(mixed).toContain('<td>0.001</td><td>—</td>')
      expect(mixed).toContain('<td>0.001</td><td>100</td>')
    }
    if (venue === 'bingx') {
      expect(activity).toContain('Spread · bps')
      const waiting = render('Activity', { ...execution, account: { ...account, activity: [
        { ...account.activity[0], reason: 'Insufficient depth within the price bound. Waiting for liquidity within the signal window.' },
        { ...account.activity[0], reason: 'Signal expired while waiting for depth within the price bound.' },
      ] } })
      expect(waiting).toContain('Aguardando liquidez dentro do limite de preço')
      expect(waiting).toContain('Prazo vencido durante a espera por liquidez')
      expect(activity).toContain('6.1600')
    } else {
      expect(activity).not.toContain('Spread · bps')
    }
    const tabLabels = (html: string) => [...html.matchAll(/aria-pressed="(?:true|false)">([^<]+)<\/button>/g)]
      .map((match) => match[1])
    expect(tabLabels(activity)).toEqual(['Fills', 'Orders', 'Funding', 'Activity'])
    expect(tabLabels(render('Activity', { view: { venue: 'paper', accountId: '' } }))).toEqual(tabLabels(activity))
  })

  it('shows missing live account state without falling back to the paper wallet', () => {
    const panel = render('positions', {
      view: { venue: 'bingx', accountId: 'selected-bingx' },
      readError: 'Execution service unavailable.',
    })
    expect(panel).toContain('Execution service unavailable.')
    expect(panel).toContain('Open Settings')
    expect(panel).not.toMatch(/View demo|Account details/)
    expect(panel).not.toContain('PAPER-POSITION')
  })
})
