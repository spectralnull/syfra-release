import type { LiveAccount, TradeOrigin } from './contracts'

const orderAmount = /^(?:0|[1-9]\d{0,17})(?:\.\d{1,18})?$/
const allocationAmount = /^(?:0|[1-9]\d{0,17})(?:\.\d{1,12})?$/
export const manualContract = /^[A-Z0-9]{1,32}-?USDT$/

export function validAmount(value: unknown, kind: 'order' | 'allocation'): value is string {
  if (typeof value !== 'string') return false
  return kind === 'allocation' ? allocationAmount.test(value) : orderAmount.test(value) && /[1-9]/.test(value)
}

export function validMarginPerSlotUsdt(value: unknown): value is string {
  return validAmount(value, 'allocation') && /[1-9]/.test(value)
}

// Decimal ledger values may be serialized in exponential notation by the worker.
export function decimalText(value: string | null | undefined): string | null {
  if (!value || value.length > 128) return null
  const match = /^(\d+)(?:\.(\d+))?(?:e([+-]?\d{1,2}))?$/i.exec(value)
  if (!match) return null
  const digits = match[1] + (match[2] ?? '')
  const point = match[1].length + Number(match[3] ?? 0)
  const whole = point > 0 ? digits.slice(0, point).padEnd(point, '0') : '0'
  const fraction = ('0'.repeat(Math.max(0, -point)) + digits.slice(Math.max(0, point))).replace(/0+$/, '')
  return whole.replace(/^0+(?=\d)/, '') + (fraction ? '.' + fraction : '')
}

export function units(value: string | null | undefined): bigint | null {
  const normalized = decimalText(value)
  if (normalized === null) return null
  const [integral, fraction = ''] = normalized.split('.')
  if (fraction.length > 64) return null
  return BigInt(integral + fraction.padEnd(64, '0'))
}

export function campaignFunds(account: LiveAccount | undefined) {
  return units(account?.allocation?.manualUsdt) !== null && (units(account?.allocation?.monitorUsdt) ?? 0n) > 0n
}

export function originLabel(origin: TradeOrigin | 'shared' | undefined) {
  return { manual: 'Manual', monitor: 'Monitor', external: 'Exchange', unknown: 'Unattributed', shared: 'Shared' }[origin ?? 'unknown']
}
