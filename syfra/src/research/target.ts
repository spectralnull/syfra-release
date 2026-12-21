import { accountName, venueName } from '../execution/presentation'
import { accountFreshness, accountHeartbeat } from '../execution/accountFreshness'
import { campaignAuthorization } from '../execution/authorization'
import type { ExecutionFeed } from '../execution/useExecution'
import type { WorkerControl } from '../strategies/control/contract'
import { mssPreset, omexStructurePreset } from './contract'
import type { ResearchRequest, ResearchTarget } from './contract'
import { campaignScope } from './campaignScope'

const defaultPaper: ResearchTarget = { venue: 'paper', accountId: null }

// A text-derived destination can become known only after a clarification.
// Such a request still belongs to its original account's journal.
export function conflictingDestination(record?: ResearchRequest | null) {
  if (record?.status !== 'blocked' || record.profile || record.receipt ||
      !record.selectedTarget || !record.target) return null
  const original = campaignScope(record.selectedTarget)
  const requested = campaignScope(record.target)
  return original && requested && original !== requested ? record.target : null
}

export function requestTarget(record?: ResearchRequest | null, submitted?: ResearchTarget) {
  if (!record && !submitted) return null
  // Older accepted receipts ran in paper and did not record a destination.
  if (record?.status === 'accepted') return record.target ?? defaultPaper
  if (record?.selectedTarget && conflictingDestination(record)) return record.selectedTarget
  return record?.target ?? record?.selectedTarget ?? submitted ?? defaultPaper
}

export function mssSimulationWallet(record?: ResearchRequest | null, control?: WorkerControl | null) {
  if (record?.profile?.preset !== mssPreset || record.target?.venue !== 'paper' || !record.receipt) return undefined
  const { campaignId, paperWalletId } = record.receipt
  if (campaignId && control?.available && control.campaignId === campaignId && control.mssPaperExecution !== undefined)
    return control.mssPaperExecution && control.paperEntries !== false ? control.paperWalletId : undefined
  return paperWalletId
}

export function isResearchTarget(value: unknown): value is ResearchTarget {
  if (!value || typeof value !== 'object') return false
  const target = value as ResearchTarget
  if (target.accountId !== null && (typeof target.accountId !== 'string' || !target.accountId))
    return false
  if (target.venue === 'paper') return target.environment == null
  if (target.venue !== 'bybit' && target.venue !== 'bingx') return false
  return (
    target.environment == null ||
    target.environment === 'mainnet' ||
    target.environment === (target.venue === 'bybit' ? 'testnet' : 'vst')
  )
}

export function selectedResearchTarget(e: ExecutionFeed): ResearchTarget {
  if (e.view.venue === 'paper')
    return { venue: 'paper', accountId: e.status?.paper?.activeWalletId ?? null }
  return {
    venue: e.view.venue,
    accountId: e.account?.id ?? (e.view.accountId || null),
    environment: e.account?.environment ?? null,
  }
}

export function targetAccount(target: ResearchTarget, e: ExecutionFeed) {
  if (target.venue === 'paper' || !target.environment || !target.accountId) return
  return e.status?.live?.accounts.find(
    (a) =>
      a.id === target.accountId && a.venue === target.venue && a.environment === target.environment,
  )
}

export function researchCanAuthorize(
  record: ResearchRequest | null | undefined,
  activeCampaignId: string | null | undefined,
  execution: ExecutionFeed,
) {
  if (record?.status !== 'accepted' || record.destinationReplayGap || record.profile?.preset === omexStructurePreset ||
      (record.profile?.intent === 'start_research_and_paper' && record.profile.stockUniverse) || !record.target || !activeCampaignId ||
      activeCampaignId !== record.receipt?.campaignId) return false
  const account = targetAccount(record.target, execution)
  return !!account && campaignAuthorization(account, execution, {
    requestId: record.requestId, campaignId: activeCampaignId,
  }).ready
}

export function researchReceiptMessage(
  record: ResearchRequest | null | undefined,
  activeCampaignId: string | null | undefined,
  execution: ExecutionFeed,
) {
  const conflict = conflictingDestination(record)
  if (conflict && record?.selectedTarget)
    return `Pedido aberto em ${describeTarget(record.selectedTarget, execution)}. O texto indica ${describeTarget(conflict, execution)}. Confira a seleção na barra superior e use Nova pesquisa para revisar o texto antes de enviar.`
  if (record?.profile?.intent === 'start_research_and_paper' && record.profile.stockUniverse)
    return [record.message, record.destinationReplayGap].filter(Boolean).join(' ')
  if (record?.status === 'accepted' && record.destinationReplayGap)
    return 'Pesquisa aceita pelo Factory na Bybit. ' + record.destinationReplayGap + ' Sem autorização Live.'
  if (record?.status !== 'accepted' || record.executorStart !== 'blocked' || !record.target || !record.message)
    return record?.message
  const initialReport = 'Registro da inicialização · ' + record.message
  if (!activeCampaignId || record.receipt?.campaignId !== activeCampaignId ||
    execution.readError || execution.status?.liveError) return initialReport
  const account = targetAccount(record.target, execution)
  if (researchCanAuthorize(record, activeCampaignId, execution)) {
    return 'Executor pronto. Aguardando sua autorização para as entradas live desta campanha.'
  }
  if (account?.mode === 'observe' && account.campaignPolicyError)
    return campaignAuthorization(account, execution, { requestId: record.requestId, campaignId: activeCampaignId }).reason
  if (!account?.connected || account.mode !== 'live' || account.campaignId !== activeCampaignId ||
    account.researchRequestId !== record.requestId) return initialReport
  const freshness = accountFreshness(accountHeartbeat(account, execution.status?.live?.workerHeartbeatMs), account)
  if (freshness === 'heartbeat') return initialReport
  if (freshness === 'reconciliation') return 'Execução live autorizada. Aguardando conciliação da conta.'
  // The current binding supersedes the initial start failure even while the private stream resynchronizes.
  return account.error || undefined
}

export function describeTarget(target: ResearchTarget, execution: ExecutionFeed) {
  if (target.venue === 'paper') return ['Paper', target.accountId].filter(Boolean).join(' · ')
  const account = targetAccount(target, execution)
  return [
    'Live',
    venueName(target.venue),
    account ? accountName(account) : (target.accountId ?? 'sem conta'),
    target.environment,
  ]
    .filter(Boolean)
    .join(' · ')
}
