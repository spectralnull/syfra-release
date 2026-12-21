import { paperOrderLabel } from '../../execution/paperOrderModes'
import type { PaperFill, PaperOrder, PaperPortfolio } from './portfolio'

export interface PaperActivityRow {
  id: string
  time: string | null
  symbol: string | null
  strategyId: string | null
  result: string
  reference: string | null
}

const exitPurposes: Record<string, string> = {
  stop_loss: 'stop',
  take_profit: 'target',
  time_exit: 'exit',
  stop_and_reverse: 'exit',
  signal_exit: 'exit',
}

// Paper writes one final fill per order. Entry fills carry the directional receipt.
// Older close fills have only the exit reason, exact fill instant, price and quantity.
function sameFill(order: PaperOrder, fill: PaperFill, entry: boolean) {
  if ((order.status !== 'filled' && order.status !== 'partially_filled_cancelled') ||
      !fill.symbol || fill.symbol !== order.symbol ||
      !fill.strategyId || fill.strategyId !== order.strategyId ||
      !fill.campaignId || fill.campaignId !== order.campaignId ||
      !fill.side || fill.side !== order.side) return false
  const purpose = entry ? 'entry' : exitPurposes[fill.reason ?? '']
  if (!purpose || purpose !== order.purpose) return false
  if (entry && order.receiptId && fill.receiptId) return order.receiptId === fill.receiptId
  return !!fill.time && !!order.updatedAt && Date.parse(fill.time) === Date.parse(order.updatedAt) &&
    fill.price !== null && fill.price === order.fillPrice &&
    fill.quantity !== null && fill.quantity === (order.filledQuantity ?? order.quantity)
}

function describe(...parts: (string | null | undefined)[]) {
  return parts.filter(Boolean).join(' · ').replaceAll('_', ' ')
}

export function paperActivity(portfolio: PaperPortfolio): PaperActivityRow[] | null {
  const { orders, fills, signals } = portfolio
  if (orders == null && fills == null && signals == null) return null
  const events: PaperActivityRow[] = []
  for (const order of orders ?? []) {
    events.push({
      id: 'order:' + order.id,
      time: order.updatedAt ?? order.createdAt,
      symbol: order.symbol,
      strategyId: order.strategyId,
      result: describe(order.purpose ? order.purpose + ' order' : 'order',
        order.mode && paperOrderLabel(order.mode), order.status, order.reason),
      reference: order.id,
    })
  }
  for (const signal of signals ?? []) {
    if ((!signal.entryReason && !signal.reversal) || !['long', 'short'].includes(signal.side ?? '')) continue
    events.push({
      id: JSON.stringify(['decision', signal.campaignId, signal.strategyId, signal.symbol,
        signal.side, signal.entryReceiptId, signal.time, signal.reversal]),
      time: signal.time,
      symbol: signal.symbol,
      strategyId: signal.strategyId,
      result: signal.reversal ?? describe('Entry not admitted', signal.entryReason),
      reference: signal.entryReceiptId,
    })
  }
  for (const fill of fills ?? []) {
    const entry = fill.action === 'entry' || fill.action === 'open'
    const reduction = fill.action === 'reduce'
    if (!entry && !reduction && fill.action !== 'exit' && fill.action !== 'close') continue
    if (orders?.some((order) => sameFill(order, fill, entry))) continue
    events.push({
      id: JSON.stringify(['fill', fill.campaignId, fill.strategyId, fill.symbol, fill.action,
        fill.receiptId, fill.time, fill.side, fill.quantity, fill.price]),
      time: fill.time,
      symbol: fill.symbol,
      strategyId: fill.strategyId,
      result: describe(entry ? 'Entry filled' : reduction ? 'Partial exit filled' : 'Exit filled', fill.reason),
      reference: fill.receiptId ?? null,
    })
  }
  return events.sort((a, b) => {
    if (!a.time) return b.time ? 1 : 0
    if (!b.time) return -1
    return Date.parse(b.time) - Date.parse(a.time)
  })
}
