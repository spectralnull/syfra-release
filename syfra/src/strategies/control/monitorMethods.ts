export const monitorOrderLabels = {
  market: 'Market Order',
  limit_gtc: 'Limite GTC',
  ioc: 'IOC',
  fok: 'Limite FOK',
  chase_once: 'Chase Order único',
  chase_continuous: 'Chase Order contínuo',
} as const

export type MonitorOrderMode = keyof typeof monitorOrderLabels
export type MonitorLeg =
  | { mode: 'market' | 'limit_gtc' | 'ioc' | 'fok' }
  | { mode: 'chase_once'; expirySeconds: number }
  | { mode: 'chase_continuous'; expirySeconds: number; maxAttempts: number }
export interface BingxProtection {
  stop: { mode: 'sweep' } | { mode: 'rr' | 'atr' | 'roi'; multiple: number }
  target: { mode: 'rr' | 'atr' | 'roi'; multiple: number }
}
export interface MonitorExecution {
  entry: MonitorLeg
  exit: MonitorLeg
  protection?: BingxProtection
}

function positiveInteger(value: unknown) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

export function isMonitorLeg(value: unknown): value is MonitorLeg {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const leg = value as Record<string, unknown>
  const keys = Object.keys(leg).length
  switch (leg.mode) {
    case 'market':
    case 'limit_gtc':
    case 'ioc':
    case 'fok':
      return keys === 1
    case 'chase_once':
      return keys === 2 && positiveInteger(leg.expirySeconds)
    case 'chase_continuous':
      return keys === 3 && positiveInteger(leg.expirySeconds) && positiveInteger(leg.maxAttempts)
    default:
      return false
  }
}

function isPositiveMultiple(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0
}

export function isBingxProtection(value: unknown): value is BingxProtection {
  if (!value || typeof value !== 'object' || Object.keys(value).length !== 2) return false
  const { stop, target } = value as Record<string, unknown>
  if (!stop || typeof stop !== 'object' || !target || typeof target !== 'object') return false
  const sl = stop as Record<string, unknown>
  const tp = target as Record<string, unknown>
  const validStop = sl.mode === 'sweep' ? Object.keys(sl).length === 1 :
    (sl.mode === 'atr' || sl.mode === 'roi' || (sl.mode === 'rr' && tp.mode !== 'rr')) &&
    Object.keys(sl).length === 2 && isPositiveMultiple(sl.multiple)
  return validStop && (tp.mode === 'rr' || tp.mode === 'atr' || tp.mode === 'roi') &&
    Object.keys(tp).length === 2 && isPositiveMultiple(tp.multiple)
}

export function isMonitorExecution(value: unknown): value is MonitorExecution {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const policy = value as Record<string, unknown>
  const hasProtection = Object.hasOwn(policy, 'protection')
  return Object.keys(policy).length === (hasProtection ? 3 : 2) &&
    isMonitorLeg(policy.entry) && isMonitorLeg(policy.exit) &&
    (!hasProtection || isBingxProtection(policy.protection))
}

export function describeLeg(leg: MonitorLeg) {
  const parts: string[] = [monitorOrderLabels[leg.mode]]
  if ('maxAttempts' in leg) parts.push(leg.maxAttempts + ' reajustes')
  if ('expirySeconds' in leg) parts.push(leg.expirySeconds + ' s')
  return parts.join(' · ')
}

export function describeBingxProtection({ stop, target }: BingxProtection) {
  const number = (multiple: number) => multiple.toLocaleString('pt-BR', { maximumSignificantDigits: 12 })
  const stopLabel = stop.mode === 'sweep' ? 'extremo do sweep' :
    stop.mode === 'atr' ? number(stop.multiple) + '× ATR14' :
    stop.mode === 'rr' ? 'distância do alvo ÷ ' + number(stop.multiple) : '−' + number(stop.multiple) + '% ROI'
  const targetLabel = target.mode === 'rr' ? number(target.multiple) + 'R' :
    target.mode === 'atr' ? number(target.multiple) + '× ATR14' : '+' + number(target.multiple) + '% ROI'
  return 'Stop · ' + stopLabel + ' / Alvo · ' + targetLabel
}
