import { CampaignAuthorization } from '../execution/CampaignAuthorization'
import { campaignFunds } from '../execution/allocation'
import type { ResearchTarget } from './contract'
import { targetAccount } from './target'
import type { ResearchSession } from './useResearch'

export function ResearchLiveControls({
  session: s,
  target,
  composing,
  onSettings,
}: {
  session: ResearchSession
  target: ResearchTarget
  composing: boolean
  onSettings: () => void
}) {
  if (target.venue === 'paper') return null
  const e = s.execution
  const boundAccount = targetAccount(target, e)
  const account = boundAccount?.registered === false ? undefined : boundAccount
  const readError = e.readError || e.status?.liveError
  const notice = readError || e.message || account?.error
  const record = composing ? undefined : s.ticket?.record
  if (record?.stockStudies || (record?.profile?.intent === 'start_research_and_paper' && record.profile.stockUniverse))
    return <p className="research-notice" role="status">Perpétuos TradFi · execução Live sem homologação operacional.</p>
  const accepted = record?.status === 'accepted' && record.target && record.target.venue !== 'paper'
  const gap = accepted && record.destinationReplayGap
  const campaign = accepted && !gap ? record.receipt?.campaignId : null
  const otherCampaign = campaign && s.activeCampaignId && campaign !== s.activeCampaignId
  // Account policy and controller status are fetched independently. A policy
  // bound to this exact receipt can be reviewed while the controller catches up.
  const reviewMatches = Boolean(campaign && account?.mode === 'observe' &&
    [account.campaignPolicy, account.campaignPolicyPreview].some(policy =>
      policy?.campaignId === campaign && policy.researchRequestId === record?.requestId))
  const reviewVisible = record && campaign && account && (!otherCampaign || reviewMatches)
  const controllerMessage = otherCampaign ? 'O controlador ainda informa outra campanha no Factory.' :
    'Aguardando a identificação da campanha ativa pelo Factory.'
  return (
    <section className="research-live" aria-label="Execução live da pesquisa">
      <div className="research-live-state" role="status">
        <span>
          {readError || !e.status?.live
            ? 'Verificação indisponível'
            : !account
              ? 'Sem conta selecionada'
              : account.connected
                ? 'Conta conectada'
                : 'Conta desconectada'}
        </span>
        {account?.connected && account.available != null && (
          <small>Disponível · {account.available} USDT</small>
        )}
        {account && account.mode === 'observe' && (!account.connected || account.error) && (
          <button
            type="button"
            className="st-action"
            disabled={Boolean(e.busy || readError || s.blocked)}
            onClick={() => void e.submit({ action: 'connect', accountId: account.id })}
          >
            Conectar e verificar
          </button>
        )}
        {account?.connected && !campaignFunds(account) && <small>Defina uma parcela para o Monitor em Settings.</small>}
        {(!account || !campaignFunds(account)) && (
          <button type="button" className="worker-link" onClick={onSettings}>
            Abrir configurações
          </button>
        )}
      </div>
      {gap && (
        <p className="research-notice" role="status">
          Mineração na Bybit. {gap} Para validar a execução Live, faça uma nova prévia com o histórico da BingX.
        </p>
      )}
      {accepted && !gap && (!campaign || (otherCampaign && !reviewMatches)) && (
        <p className="research-notice">
          {controllerMessage}
        </p>
      )}
      {reviewVisible && (
        <div className="account-settings research-authorization">
          <CampaignAuthorization
            key={[record.requestId, campaign, target.venue, target.environment, account.id].join(
              ':',
            )}
            account={account}
            execution={e}
            research={{ requestId: record.requestId, campaignId: campaign }}
            controllerHold={s.blocked || (s.activeCampaignId !== campaign ? controllerMessage : undefined)}
          />
        </div>
      )}
      {notice && (composing || notice !== s.receiptMessage) && (
        <p className="research-notice" role="status">
          {notice}
        </p>
      )}
    </section>
  )
}
