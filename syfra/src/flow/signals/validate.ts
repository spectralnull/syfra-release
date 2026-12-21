import { executionOutcomeStates } from './types'
import type { ExecutionOutcome, SideReceipt, SignalDetail, SignalEvent, SignalTapeSnapshot } from './types'

function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function time(value: unknown) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 && value <= 8.64e15
}

function textOrNull(value: unknown) {
  return value === null || typeof value === 'string'
}

function strings(value: unknown) {
  return Array.isArray(value) && value.every((s) => typeof s === 'string')
}

function receipt(value: unknown): value is SideReceipt | null {
  if (value === null) return true
  return object(value) &&
    (value.outcome === null || value.outcome === 'PASS' || value.outcome === 'FAIL' || value.outcome === 'UNAVAILABLE' || value.outcome === 'DISABLED') &&
    (value.indicators === undefined || object(value.indicators) && Object.values(value.indicators).every(Number.isFinite)) &&
    (value.eventId === undefined || textOrNull(value.eventId)) &&
    (value.exitPolicy === undefined || textOrNull(value.exitPolicy)) &&
    (value.confirmedAt == null || time(value.confirmedAt)) &&
    strings(value.reasons) && textOrNull(value.zoneSource) && textOrNull(value.receiptId) &&
    (value.evaluatedAt === null || time(value.evaluatedAt)) &&
    (value.validUntil === null || time(value.validUntil))
}

function event(value: unknown): value is SignalEvent {
  return object(value) &&
    typeof value.id === 'string' && !!value.id && typeof value.symbol === 'string' && !!value.symbol &&
    typeof value.entryKey === 'string' && !!value.entryKey && textOrNull(value.entryRule) &&
    (value.paperEntries === undefined || typeof value.paperEntries === 'boolean') &&
    textOrNull(value.entryReceiptId) && (value.side === null || value.side === 'long' || value.side === 'short') &&
    time(value.barEnd) && (value.detectedAt === null || time(value.detectedAt)) &&
    textOrNull(value.referencePrice) && strings(value.strategies) && receipt(value.long) && receipt(value.short)
}

export function isSignalPage(value: unknown): value is SignalTapeSnapshot {
  return object(value) &&
    (value.status === 'ready' || value.status === 'waiting' || value.status === 'unavailable') &&
    (typeof value.campaignId === 'string' || (value.campaignId === null && value.status !== 'ready')) &&
    (value.cursorExpired === undefined || typeof value.cursorExpired === 'boolean') &&
    (value.heartbeatAt === null || (typeof value.heartbeatAt === 'string' && Number.isFinite(Date.parse(value.heartbeatAt)))) &&
    textOrNull(value.nextCursor) && Array.isArray(value.events) && value.events.every(event)
}

function reversal(value: unknown) {
  return object(value) && time(value.receivedAt) && time(value.decisionAt) &&
    typeof value.recovered === 'boolean' && ['long', 'short', 'flat'].includes(String(value.desired)) &&
    ['long', 'short', 'flat'].includes(String(value.actual)) &&
    strings([value.policy, value.desired, value.actual, value.reason, value.residual]) &&
    Array.isArray(value.legs) && value.legs.length <= 2 && value.legs.every(leg =>
      object(leg) && (leg.leg === 'close' || leg.leg === 'open') && time(leg.at) &&
      strings([leg.side, leg.receiptId, leg.orderId, leg.quantity, leg.price, leg.nominal, leg.fee]))
}

function outcome(value: unknown): value is ExecutionOutcome {
  return object(value) && executionOutcomeStates.some((s) => s === value.status) &&
    (value.reversal === undefined || reversal(value.reversal)) &&
    typeof value.message === 'string' && (value.at === undefined || time(value.at)) &&
    (value.spreadBps == null || typeof value.spreadBps === 'string' && /^\d+(?:\.\d+)?$/.test(value.spreadBps)) &&
    (value.orderType === undefined || value.orderType === 'Market' || value.orderType === 'Limit') &&
    (value.timeInForce === undefined || value.timeInForce === 'GTC' || value.timeInForce === 'IOC' || value.timeInForce === 'FOK') &&
    (value.chaseLegs === undefined || typeof value.chaseLegs === 'number' && Number.isSafeInteger(value.chaseLegs) && value.chaseLegs > 0) &&
    [value.entryDeadlineMs, value.lateFillMs].every((stamp) => stamp === undefined || time(stamp)) &&
    [value.strategyId, value.quantity, value.orderQuantity, value.orderStatus, value.symbol, value.limitPrice, value.chaseReason, value.depthNote]
      .every((field) => field === undefined || typeof field === 'string')
}

export function isSignalDetail(value: unknown): value is SignalDetail {
  return object(value) && typeof value.id === 'string' && typeof value.campaignId === 'string' &&
    textOrNull(value.entryReceiptId) && Array.isArray(value.outcomes) && value.outcomes.every(outcome)
}
