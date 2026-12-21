import { entryHoldMessage, venueName } from '../../execution/presentation'
import { campaignFunds } from '../../execution/allocation'
import { accountFreshness, accountHeartbeat, privateStreamChanged } from '../../execution/accountFreshness'
import type { ExecutionFeed } from '../../execution/useExecution'
import type { WorkerControl, LiveStartTarget } from './contract'
import { monitorSignalsOnly, researchWorkersStarted } from './workerSummary'

interface StartControl {
  label: string
  disabled: boolean
  detail?: string
  target?: LiveStartTarget
}

export function campaignStart(
  status: WorkerControl | null,
  execution: Pick<ExecutionFeed, 'view' | 'account' | 'readError' | 'status' | 'liveStale'>,
): StartControl {
  const started = status ? researchWorkersStarted(status) : false
  const { account, view } = execution
  const verb = status?.intent === 'pause' ? 'Retomar' : status?.intent === 'start' ? 'Recuperar' : 'Iniciar'
  if (status?.lastCommand?.action === 'reset') return { label: 'Iniciar Factory', disabled: true }
  if (view.venue === 'paper') {
    if (status?.paperEntries === false) {
      return { label: 'Iniciar Factory', disabled: true, detail: 'Selecione a conta live da campanha para retomar.' }
    }
    return {
      label: verb + (status && !monitorSignalsOnly(status) ? ' Factory + Paper' : ' Factory'),
      disabled: !status?.available || started,
    }
  }
  const venue = venueName(view.venue)
  const label = started ? `Iniciar executor ${venue}` : `${verb} Factory + ${venue}`
  const blocked = (detail: string): StartControl => ({ label, disabled: true, detail })
  if (!status?.available) return blocked('Aguardando o controlador.')
  if (execution.readError || execution.status?.liveError || !execution.status?.live)
    return blocked('Estado da conta indisponível.')
  if (!account || account.registered === false || account.venue !== view.venue || (view.accountId && view.accountId !== account.id))
    return blocked(`Selecione uma conta ${venue} em Settings.`)
  if (!account.connected) return blocked('Conecte e verifique esta conta em Settings.')
  if (!campaignFunds(account)) return blocked('Defina o saldo do Monitor em Settings → Distribuição do saldo.')
  if (account.mode === 'draining') return blocked('Conta em encerramento de posições.')
  if (account.mode === 'live') {
    if (!status.campaignId || account.campaignId !== status.campaignId || !account.authorizedPolicyRef)
      return blocked('Conta sem autorização para esta campanha.')
    if (account.campaignPolicy && account.authorizedPolicyRef !== account.campaignPolicy.policyRef)
      return blocked('A política mudou. Revise a autorização live em Settings.')
  } else if (status.paperEntries !== false) {
    return blocked('Selecione uma campanha para esta conta live.')
  }

  const service = status.liveService?.state
  if (!service || service === 'unknown') return blocked('Estado do executor indisponível.')
  if (service === 'missing') return blocked('Executor não instalado.')
  if (service === 'activating' || service === 'deactivating')
    return blocked(service === 'activating' ? 'Iniciando executor…' : 'Desligando executor…')
  const target = { venue: account.venue, accountId: account.id, environment: account.environment }
  if (service !== 'active') {
    if (account.workerScope !== 'dedicated' && execution.status.live.accounts.some((entry) =>
      entry.registered !== false && entry.id !== account.id && entry.mode !== 'observe' && entry.workerScope !== 'dedicated'))
      return blocked('Outra conta em operação ou encerramento compartilha este executor. Revise as contas em Settings.')
    return {
      label,
      target,
      disabled: false,
      detail: account.mode === 'live'
        ? 'Campanha com autorização registrada.'
        : 'Autorização live pendente.',
    }
  }
  let detail = account.campaignPolicyError || 'Autorize entradas live em Settings.'
  if (account.mode === 'live') {
    switch (accountFreshness(accountHeartbeat(account, execution.status.live.workerHeartbeatMs), account)) {
      case 'heartbeat':
        detail = 'Live autorizado · aguardando heartbeat atual do executor.'
        break
      case 'account-error':
        if (account.error === 'BingX private stream is connecting. Live entries await reconciliation.' ||
            privateStreamChanged(account)) {
          detail = 'Live autorizado · conciliando o stream privado da BingX antes de admitir novas entradas.'
        } else {
          detail = 'Live autorizado · ' + (entryHoldMessage(account) || account.error)
        }
        break
      case 'reconciliation':
        detail = 'Live autorizado · aguardando conciliação atual da conta.'
        break
      case 'current':
        detail = execution.liveStale
          ? 'Live autorizado · aguardando atualização da conta.'
          : 'Live autorizado · Conta conciliada para esta campanha.'
    }
  }
  return { label, target, disabled: started, detail }
}
