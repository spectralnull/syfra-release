import { campaignFunds, validMarginPerSlotUsdt } from './allocation'
import { accountHeartbeat } from './accountFreshness'
import { currentCatalog } from './BingxCoverage'
import { isMonitorExecution } from '../strategies/control/monitorMethods'
import type { CampaignPolicy, LiveAccount, LivePolicy } from './contracts'
import { venueName } from './presentation'
import type { ExecutionFeed } from './useExecution'

export type ResearchBinding = { requestId: string; campaignId: string }
type MonitorEntryMode = 'ioc' | NonNullable<LivePolicy['bingxEntryMode' | 'bybitEntryMode']>

export function monitorEntryMode(venue: LiveAccount['venue'], policy: LivePolicy): MonitorEntryMode {
  return (venue === 'bingx' ? policy.bingxEntryMode : policy.bybitEntryMode) ?? 'ioc'
}

export type EntryPreference = { scope: string; mode: MonitorEntryMode }

export function entryAlternatives(venue: LiveAccount['venue'], published: CampaignPolicy | null): CampaignPolicy[] {
  if (!published || published.monitorExecution || published.policy.bybitEntryMode || published.policy.bingxEntryMode)
    return []
  const { marketEntryRef, passiveChaseRef, policyRef } = published
  const refs = [marketEntryRef, passiveChaseRef, published.gtcEntryRef, published.fokEntryRef].filter(Boolean)
  if (venue === 'bingx' && new Set(refs).size !== refs.length) return []
  const alternatives: CampaignPolicy[] = []
  function validRef(ref: string | undefined): ref is string {
    return typeof ref === 'string' && /^[0-9a-f]{64}$/.test(ref) && ref !== policyRef
  }
  if (validRef(marketEntryRef)) {
    const market = venue === 'bybit' ? { bybitEntryMode: 'market' as const } : { bingxEntryMode: 'market' as const }
    alternatives.push({ ...published, policyRef: marketEntryRef, policy: { ...published.policy, ...market } })
  }
  if (venue === 'bingx') {
    for (const [ref, mode] of [[published.gtcEntryRef, 'limit_gtc'], [published.fokEntryRef, 'fok']] as const) {
      if (validRef(ref)) alternatives.push({ ...published, policyRef: ref, policy: { ...published.policy, bingxEntryMode: mode } })
    }
  }
  if (venue === 'bingx' && validRef(passiveChaseRef)) {
    alternatives.push({ ...published, policyRef: passiveChaseRef, policy: { ...published.policy, bingxEntryMode: 'passive_gtc_chase' } })
  }
  return alternatives
}

export function campaignEntryChoice(
  account: Pick<LiveAccount, 'id' | 'venue' | 'environment'>,
  published: CampaignPolicy | null,
  review: CampaignPolicy | null,
  preference: EntryPreference | null,
) {
  const base = published ?? review
  const scope = JSON.stringify([account.id, account.venue, account.environment, base?.campaignId, base?.researchRequestId])
  const defaultMode: MonitorEntryMode = base ? monitorEntryMode(account.venue, base.policy) : 'ioc'
  const selectable = base && !base.monitorExecution && defaultMode === 'ioc'
  const mode: MonitorEntryMode = selectable && preference?.scope === scope ? preference.mode : defaultMode
  const supported = entryAlternatives(account.venue, published)
  const planned = selectable ? entryAlternatives(account.venue, review) : []
  const matchesMode = (option: CampaignPolicy) => monitorEntryMode(account.venue, option.policy) === mode
  const supportedModes = new Set(supported.map(option => monitorEntryMode(account.venue, option.policy)))
  const supportedRefs = new Set(supported.map(option => option.policyRef))
  const alternatives = [...supported, ...planned.filter(option => !supportedRefs.has(option.policyRef) &&
    !supportedModes.has(monitorEntryMode(account.venue, option.policy)))]
  const selected = mode === defaultMode ? base : alternatives.find(matchesMode) ?? null
  const signed = mode === defaultMode ? published : supported.find(matchesMode) ?? null
  const marketSupported = supportedModes.has('market') ||
    Boolean(published && monitorEntryMode(account.venue, published.policy) === 'market')
  return { base, scope, mode, alternatives, selected, signed, marketSupported, hasSupportedAlternatives: supported.length > 0 }
}

function matchesCampaign(candidate: CampaignPolicy | null | undefined, venue: LiveAccount['venue'], research?: ResearchBinding): candidate is CampaignPolicy {
  return !!candidate && candidate.source === 'algomaker' && !!candidate.campaignId &&
    /^[0-9a-f]{64}$/.test(candidate.policyRef) && !!candidate.policy &&
    (candidate.policy.positionSizing === undefined || candidate.policy.positionSizing === 'margin_per_slot') &&
    (candidate.policy.marginPerSlotUsdt === undefined || (venue === 'bingx' &&
      candidate.policy.positionSizing === 'margin_per_slot' && validMarginPerSlotUsdt(candidate.policy.marginPerSlotUsdt))) &&
    (candidate.monitorExecution === undefined || isMonitorExecution(candidate.monitorExecution)) &&
    candidate.balanceCap === 'availableAtAuthorization' &&
    (!research || (candidate.campaignId === research.campaignId && candidate.researchRequestId === research.requestId))
}

export function campaignAuthorization(
  account: LiveAccount,
  execution: ExecutionFeed,
  research?: ResearchBinding,
) {
  const proposal = matchesCampaign(account.campaignPolicy, account.venue, research) ? account.campaignPolicy : null
  const preview = account.campaignPolicyPreview
  const review = matchesCampaign(preview, account.venue, research) && preview.researchRequestId &&
    (!account.campaignPolicy || (proposal?.policyRef === preview.policyRef && proposal.campaignId === preview.campaignId &&
      proposal.researchRequestId === preview.researchRequestId))
    ? preview : null
  const heartbeat = accountHeartbeat(account, execution.status?.live?.workerHeartbeatMs)
  const age = heartbeat == null ? Infinity : Date.now() - heartbeat
  const catalog = account.environment === 'testnet' ? undefined : execution.status?.live?.catalogs?.[account.environment]
  let reason = ''
  if (execution.readError || execution.status?.liveError) {
    reason = execution.readError || execution.status?.liveError || ''
  } else if (!account.connected) {
    reason = 'Conecte e verifique a conta selecionada em Settings.'
  } else if (!campaignFunds(account)) {
    reason = 'Defina uma parcela positiva para o Monitor em Settings → Distribuição do saldo.'
  } else if (!proposal) {
    reason = account.campaignPolicyError === 'Resume the research campaign before opening new live positions.'
      ? 'Campanha pausada. Retome o Factory e o Monitor desta conta em Actions para autorizar a execução na ' + venueName(account.venue) + '.'
      : account.campaignPolicyError || 'Aguardando a política de execução da campanha publicada pelo AlgoMaker.'
  } else if (account.venue === 'bingx' && proposal.policy.universe === 'intersection' && (!currentCatalog(catalog) || !catalog?.symbols.length)) {
    reason = 'Aguardando o catálogo de contratos elegíveis na BingX.'
  } else if (!(age >= 0 && age < 120_000)) {
    reason = 'Aguardando heartbeat do executor da ' + venueName(account.venue) + '.'
  }
  return { proposal, review, reason, ready: account.mode === 'observe' && !reason }
}
