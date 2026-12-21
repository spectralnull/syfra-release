import type { LiveAccount, LivePolicy } from './contracts'
import { privateStreamChanged } from './accountFreshness'

export const venueName = (venue: 'bybit' | 'bingx') => (venue === 'bybit' ? 'Bybit' : 'BingX')

export function accountErrorMessage(account?: LiveAccount) {
  return privateStreamChanged(account)
    ? 'Conferindo ordens, posições e saldo com a BingX.'
    : account?.error
}

export function fundingNotice(account?: LiveAccount) {
  const symbols = account?.fundingPendingSymbols
  return symbols?.length
    ? `Funding pendente · ${symbols.join(', ')}. A BingX limitou a consulta. O resultado líquido será atualizado após a conciliação.`
    : null
}

export function entryHoldMessage(account?: LiveAccount) {
  switch (account?.entryHold) {
    case 'unattributed-open-order':
      return 'Novas entradas suspensas. Há ordem aberta na corretora sem vínculo confirmado no syfra. Consulte Executions → Orders.'
    case 'order-pending-reconciliation':
      return 'Novas entradas suspensas. O executor aguarda a confirmação de uma ordem. Consulte Executions → Orders.'
    case 'fill-history-pending':
      return 'Histórico de execuções da BingX em conciliação. Novas entradas e fechamentos pelo syfra suspensos.'
    default:
      return null
  }
}

export function manualDestination(venue: 'paper' | 'bingx' | 'bybit', account?: LiveAccount) {
  if (venue === 'paper') return 'Paper'
  if (!account || account.venue !== venue) return venueName(venue)
  const environment = { mainnet: 'Mainnet', testnet: 'Testnet', vst: 'VST' }[account.environment]
  const name = venueName(venue) + ' ' + environment
  const destination = account.environment === 'mainnet' ? name + ' Live' : name
  return account.alias.toLowerCase() === name.toLowerCase() ? destination : destination + ' · ' + account.alias
}
export function formatSpreadBps(value?: string | null) {
  if (!value) return null
  const measured = Number(value)
  return Number.isFinite(measured) && measured >= 0 ? measured.toFixed(4) : null
}
export function accountName(account: { id: string; alias: string }) {
  return account.id === account.alias ? account.alias : account.alias + ' (' + account.id + ')'
}
export function utcTime(ms: number | null | undefined) {
  return typeof ms === 'number' && Number.isFinite(new Date(ms).getTime())
    ? new Date(ms).toISOString().slice(0, 19).replace('T', ' ') + ' UTC'
    : '—'
}
export function contractScope(policy: LivePolicy) {
  if (policy.universe === 'intersection') return 'Aprovados na campanha e elegíveis na BingX'
  if (policy.universe === 'campaign') return 'Aprovados na campanha Bybit Linear'
  return policy.symbols.join(', ')
}
export function budgetSummary(account: LiveAccount | null | undefined) {
  if (account?.mode === 'live' || account?.mode === 'draining')
    return { label: account.policy?.positionSizing ? 'Authorized margin' : 'Authorized budget', value: account.policy?.budgetUsdt }
  if (account?.observing)
    return { label: account.policy?.positionSizing ? 'Observation margin' : 'Observation budget', value: account.policy?.budgetUsdt }
  const proposal = account?.campaignPolicy?.policy
  return { label: proposal?.positionSizing ? 'Campaign margin' : 'Campaign cap', value: proposal?.budgetUsdt }
}

export function leverageLabel(exact?: boolean | null) {
  return exact ? 'Alavancagem exigida por contrato' : 'Alavancagem máxima por contrato'
}
