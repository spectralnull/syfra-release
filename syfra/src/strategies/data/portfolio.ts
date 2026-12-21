import { object, rows, label, metric, timestamp, type Row } from './values'
import { stockExit, stockRoute, stockUniverse, type StockExit, type StockRoute, type StockUniverse } from '../../research/stockUniverse'

const reversalReasons: Record<string, string> = {
  signal_exit: 'Saída por sinal confirmada',
  decision: 'Aguardando execução', closed: 'Saída confirmada, nova admissão pendente',
  opened: 'Entrada confirmada', same_side: 'Mesmo lado, posição mantida',
  superseded: 'Superado por sinal posterior', conflicting_signals: 'Sinais opostos no mesmo fechamento',
  admission_blocked: 'Admissão bloqueada', entry_window_expired: 'Prazo de entrada vencido',
  spread_exceeds_limit: 'Spread acima do limite', position_limit_reached: 'Sem vaga disponível',
  insufficient_funds: 'Saldo livre insuficiente', quantity_below_minimum: 'Lote abaixo do mínimo',
  funding_pending: 'Funding pendente', funding_due: 'Funding vencido', other_position: 'Posição de outra estratégia',
  missing_close_confirmation: 'Sem comprovante da saída', partial_or_uncertain_close: 'Aguardando conciliação',
  position_changed: 'Posição de origem mudou', reconcile_close: 'Conciliando saída', reconcile_open: 'Conciliando entrada',
  waiting_for_fresh_post_decision_quote: 'Aguardando cotação após a decisão',
}

export function reversalSummary(desired: string, actual: string, reason: string, closed?: string) {
  const prefix = closed ? closed.toUpperCase() + ' encerrado. ' : ''
  const explanation = reason === 'spread_exceeds_limit'
    ? desired.toUpperCase() + ' recusado por spread'
    : reversalReasons[reason] ?? reason
  return prefix + explanation + '. ' + (actual === 'flat' ? 'Posição zerada.' : 'Posição ' + actual.toUpperCase() + '.')
}

function reversalDescription(p: Row) {
  const reason = label(p.reversal_reason)
  if (!reason) return null
  const legs = object(p.legs)
  if (!p.position_policy) return ['Stop and Reverse', 'desired ' + label(p.side), 'actual ' + label(p.actual_side),
    reason, ...Object.keys(legs)].join(' · ')
  const desired = p.exit_only ? 'flat' : String(p.side)
  const summary = reversalSummary(desired, String(p.actual_side), reason, label(object(legs.close).side) ?? undefined)
  return [summary, 'Paper simulado', 'Desejado ' + desired.toUpperCase(), 'Recebido ' + timestamp(p.received_ms),
    'Decisão ' + timestamp(p.decision_ms), ...Object.values(legs).map(raw => {
      const leg = object(raw)
      return [leg.side, String(leg.quantity) + ' @ ' + leg.price, 'taxa ' + leg.fee_usdt + ' USDT', timestamp(leg.executed_ms), leg.id].join(' · ')
    })].join(' · ')
}

interface PaperEntry {
  stockRoute?: StockRoute
  symbol: string | null
  strategyId: string | null
  strategyName?: string | null
  campaignId: string | null
  side: string | null
  quantity: number | null
}

export interface PaperPosition extends PaperEntry {
  stockExit?: StockExit
  rawQuantity?: string
  origin?: 'manual' | 'monitor'
  openedMs?: number | null
  openedAt: string | null
  exitAt: string | null
  entryPrice: number | null
  markPrice: number | null
  markedAt: string | null
  fee: number | null
  funding: number | null
  pnl: number | null
  margin: number | null
  leverage: number | null
  stop: number | null
  target: number | null
}

export interface PaperOrder extends PaperEntry {
  filledQuantity?: number | null
  id: string
  receiptId?: string | null
  purpose: string | null
  mode: string | null
  status: string | null
  createdAt: string | null
  updatedAt: string | null
  limitPrice: number | null
  triggerPrice: number | null
  fillPrice: number | null
  amendments: number | null
  reason: string | null
}

export interface PaperFill extends PaperEntry {
  requestId?: string
  receiptId?: string | null
  time: string | null
  action: string | null
  price: number | null
  fee: number | null
  pnl: number | null
  reason: string | null
}

export interface PaperTrade extends PaperEntry {
  closeRequestId?: string
  origin?: 'manual' | 'monitor'
  openedAt: string | null
  closedAt: string | null
  exitReason?: string | null
  entryPrice: number | null
  exitPrice: number | null
  fees: number | null
  funding: number | null
  fundingPending: boolean | null
  realizedPnl?: number | null
  pnl: number | null
}

export interface SignalReceipt {
  outcome: string | null
  reasons: string[]
  availableAt: string | null
  validUntil: string | null
  zoneSource: string | null
}

export interface PaperSignal {
  stockRoute?: StockRoute
  strategyId: string
  campaignId: string
  symbol: string | null
  time: string
  side: string | null
  barEnd: string | null
  entryReceiptId: string | null
  entryReason?: string | null
  reversal?: string | null
  long: SignalReceipt | null
  short: SignalReceipt | null
}

export interface PaperPortfolio {
  stockUniverse?: StockUniverse
  campaignId?: string | null
  ruleVersion?: string | null
  walletId?: string
  mode: 'paper'
  replayMs?: number
  status: string | null
  heartbeatAt: string | null
  manualCloseAt?: string | null
  stale: boolean
  initialCapital: number | null
  cash: number | null
  availableMargin: number | null
  reservedMargin: number | null
  equity: number | null
  realized: number | null
  unrealized: number | null
  pendingFunding: number | null
  history: { time: string; equity: number | null }[] | null
  positions: PaperPosition[] | null
  orders: PaperOrder[] | null
  fills: PaperFill[] | null
  trades: PaperTrade[] | null
  signals: PaperSignal[] | null
  errors: string[] | null
}

function identity(raw: Row): PaperEntry {
  return {
    ...(raw.stockRoute ? { stockRoute: stockRoute(raw.stockRoute) } : {}),
    symbol: label(raw.symbol),
    strategyId: label(raw.strategy_id),
    strategyName: label(raw.strategy_name),
    campaignId: label(raw.campaign_id),
    side: label(raw.side),
    quantity: metric(raw.quantity),
  }
}

function strings(raw: unknown): string[] {
  return Array.isArray(raw)
    ? raw.filter((s): s is string => typeof s === 'string' && !!s.trim())
    : []
}

function receipt(raw: unknown): SignalReceipt | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const r = object(raw)
  return {
    outcome: label(r.outcome),
    reasons: strings(r.reasons),
    availableAt: timestamp(r.available_at),
    validUntil: timestamp(r.valid_until),
    zoneSource: label(object(r.features).zone_source),
  }
}

export function normalizePortfolio(raw: unknown, now = Date.now()): PaperPortfolio {
  const m = object(raw)
  if (m.mode !== 'paper') throw Error('Paper Monitor snapshot unavailable.')
  const heartbeatAt = timestamp(m.heartbeat_at)
  return {
    mode: 'paper',
    ...(m.stockUniverse ? { stockUniverse: stockUniverse(m.stockUniverse) } : {}),
    ...(typeof m.replay_ms === 'number' && Number.isSafeInteger(m.replay_ms) && m.replay_ms > 0 ? { replayMs: m.replay_ms } : {}),
    campaignId: label(m.campaign_id),
    ruleVersion: label(m.rule_version),
    walletId: label(m.wallet_id) ?? 'default',
    status: label(m.status),
    heartbeatAt,
    manualCloseAt: timestamp(m.manual_close_at_ms),
    stale: !heartbeatAt || now - Date.parse(heartbeatAt) > 120_000,
    initialCapital: metric(m.initial_balance_usdt),
    cash: metric(m.cash_usdt),
    availableMargin: metric(m.available_margin_usdt),
    reservedMargin: metric(m.reserved_margin_usdt),
    equity: metric(m.equity_usdt),
    realized: metric(m.realized_pnl_usdt),
    unrealized: metric(m.unrealized_pnl_usdt),
    pendingFunding: metric(m.pending_funding_count),
    history: !Array.isArray(m.equity_history)
      ? null
      : rows(m.equity_history).flatMap((p) => {
          const time = timestamp(p.time)
          return time ? [{ time, equity: metric(p.equity) }] : []
        }),
    positions: !Array.isArray(m.positions)
      ? null
      : rows(m.positions).map((p) => ({
          ...identity(p),
          ...(p.stockRoute ? { stockExit: stockExit(p) } : {}),
          rawQuantity: typeof p.quantity === 'string' ? p.quantity : undefined,
          origin: p.origin === 'manual' ? 'manual' : 'monitor',
          openedMs: typeof p.opened_ms === 'number' && Number.isSafeInteger(p.opened_ms) && p.opened_ms > 0
            ? p.opened_ms : null,
          openedAt: timestamp(p.opened_ms) ?? timestamp(p.opened_at),
          exitAt: timestamp(p.exit_ms),
          entryPrice: metric(p.entry_price),
          markPrice: metric(p.mark_price),
          markedAt: timestamp(p.mark_at_ms),
          pnl: metric(p.unrealized_pnl_usdt),
          fee: metric(p.entry_fee),
          funding: metric(p.funding_posted),
          margin: metric(p.margin_usdt),
          leverage: metric(p.leverage),
          stop: metric(p.stop_price),
          target: metric(p.target_price),
        })),
    orders: !Array.isArray(m.orders)
      ? null
      : rows(m.orders).flatMap((p) => {
          const id = label(p.order_id)
          return id ? [{
            ...identity(p), id, receiptId: label(p.receipt_id), purpose: label(p.purpose), mode: label(p.mode),
            status: label(p.status), createdAt: timestamp(p.created_ms), updatedAt: timestamp(p.updated_ms),
            filledQuantity: metric(p.filled_quantity),
            limitPrice: metric(p.limit_price), triggerPrice: metric(p.trigger_price), fillPrice: metric(p.fill_price),
            amendments: metric(p.amendments), reason: label(p.reason),
          }] : []
        }),
    fills: !Array.isArray(m.fills)
      ? null
      : rows(m.fills).map((p) => ({
          ...identity(p),
          time: timestamp(p.at_ms) ?? timestamp(p.time),
          receiptId: label(p.receipt_id),
          action: label(p.action),
          price: metric(p.price),
          requestId: typeof p.request_id === 'string' ? p.request_id : undefined,
          fee: metric(p.fee_usdt),
          pnl: metric(p.pnl_usdt),
          reason: label(p.reason),
        })),
    trades: !Array.isArray(m.trades)
      ? null
      : rows(m.trades).map((p) => {
          const fees = metric(p.fees_usdt)
          const beforeFunding = metric(p.net_before_funding)
          // Paper Monitor books both entry and exit fees in its pre-funding result.
          const realizedPnl = beforeFunding !== null && fees !== null ? beforeFunding + fees : null
          return {
            ...identity(p),
            openedAt: timestamp(p.opened_ms) ?? timestamp(p.opened_at),
            closedAt: timestamp(p.closed_at),
            exitReason: label(p.exit_reason),
            origin: p.position_origin === 'manual' ? 'manual' : 'monitor',
            closeRequestId: p.actor === 'USER' && p.method === 'MARKET' && p.intervention === 'NET_DRAG'
              && typeof p.request_id === 'string' ? p.request_id : undefined,
            entryPrice: metric(p.entry_price),
            exitPrice: metric(p.exit_price),
            fees,
            realizedPnl,
            funding: metric(p.funding_usdt),
            fundingPending: typeof p.funding_pending === 'boolean' ? p.funding_pending : null,
            pnl: metric(p.pnl),
          }
        }),
    signals: !Array.isArray(m.observations)
      ? null
      : rows(m.observations).flatMap((p) => {
          const strategyId = label(p.strategy_id)
          const campaignId = label(p.campaign_id)
          const time = timestamp(p.time)
          if (!strategyId || !campaignId || !time) return []
          const sides = object(p.receipts)
          return [
            {
              strategyId,
              campaignId,
              ...(p.stockRoute ? { stockRoute: stockRoute(p.stockRoute) } : {}),
              time,
              side: label(p.side),
              symbol: label(p.symbol),
              barEnd: timestamp(p.bar_end),
              entryReceiptId: label(p.entry_receipt_id),
              entryReason: label(p.paper_entry_reason),
              reversal: reversalDescription(p),
              long: receipt(sides.long),
              short: receipt(sides.short),
            },
          ]
        }),
    errors: Array.isArray(m.errors) ? strings(m.errors) : null,
  }
}
