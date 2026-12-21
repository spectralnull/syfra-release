import { useState, type ReactNode } from 'react'
import {
  FiActivity, FiChevronRight, FiCpu, FiFolder, FiLayers, FiPause, FiPlay, FiPlus, FiRefreshCw, FiSquare,
} from 'react-icons/fi'
import { campaignScope } from '../../research/campaignScope'
import type { ResearchSession, WorkerControls } from '../../research/useResearch'
import type { StrategyFeed } from '../data'
import { campaignStart } from './campaignStart'
import type { WorkerControl } from './contract'
import { MonitorControls } from './MonitorControls'
import { monitorSignalsOnly, researchWorkersStarted, workerSummary } from './workerSummary'

const stateLabels: Record<string, string> = {
  active: 'Ativo', activating: 'Iniciando', running: 'Em execução', completed: 'Concluído',
  paused: 'Pausado', pausing: 'Pausando', starting: 'Iniciando', warming: 'Preparando',
  resetting: 'Encerrando', waiting_approval: 'Aguardando aprovação', signals_only: 'Apenas sinais',
  blocked: 'Entradas bloqueadas', accepting: 'Entradas liberadas', degraded: 'Degradado',
  stale: 'Desatualizado', inactive: 'Inativo', unknown: 'Indisponível', missing: 'Não instalado',
  deactivating: 'Desligando', failed: 'Falha', error: 'Erro', stopped: 'Parado', idle: 'Em repouso',
}
const commandLabels = {
  start: 'Início', pause: 'Pausa da campanha', reset: 'Encerramento', research: 'Pesquisa',
  period: 'Período Paper', 'pause-monitor': 'Pausa do Monitor', 'resume-monitor': 'Retomada do Monitor',
  'configure-monitor': 'Métodos do Monitor',
}

function State({ value }: { value: string }) {
  return <span className="actions-state" data-state={value}>
    {stateLabels[value] ?? value.replaceAll('_', ' ')}
  </span>
}

interface Controls {
  workers: WorkerControls
  research: ResearchSession
}

export function ResearchButtons({ research }: Pick<Controls, 'research'>) {
  return <>
    <button className="st-action" disabled={research.sending} onClick={() => research.open('')}>
      <FiPlus /> Nova pesquisa
    </button>
    <button className="st-action" disabled={research.sending} onClick={research.showSaved}>
      <FiFolder /> Campanhas salvas
    </button>
  </>
}

export function ControllerNotice({ workers, research }: Controls) {
  const { pending, readError, status, refresh, notice, sending, retry, dismissPending } = workers
  const target = research.selectedTarget
  const command = pending && 'action' in pending ? pending : null
  const live = command?.executionTarget
  const wallet = command?.paperWalletId
  const canRetry = live
    ? target.venue === live.venue && target.accountId === live.accountId && target.environment === live.environment
    : wallet ? target.venue === 'paper' && target.accountId === wallet && status?.paperWalletId === wallet
    : target.venue === 'paper' || (command && command.action !== 'start')
  return <>
    {readError && <div className="actions-alert" role="alert">
      <span>{status ? 'Última leitura · ' : ''}{readError}</span>
      {campaignScope(target) && <button className="st-action" onClick={refresh}><FiRefreshCw /> Atualizar</button>}
    </div>}
    {status?.error && status.error !== readError && <p className="st-source-note">{status.error}</p>}
    {sending ? <p role="status">Aguardando confirmação do controlador…</p>
      : pending ? <div className="actions-alert" role="status">
        <div>
          <strong>{commandLabels[command?.action ?? 'period']} · {notice || 'Envio sem confirmação.'}</strong>
          <p>Pedido {pending.requestId}{wallet && ' · Paper ' + wallet}{live && ' · ' + live.accountId}</p>
          {!canRetry && <p>Selecione o destino original para reenviar.</p>}
        </div>
        <div className="st-playback">
          <button className="st-action" disabled={!canRetry || research.sending || (!!live && research.execution.busy)}
            onClick={retry}>Reenviar mesmo pedido</button>
          <button className="worker-link" onClick={dismissPending}
            title="Remove a tentativa local sem cancelar o comando enviado">Descartar tentativa local</button>
        </div>
      </div>
      : notice && <p role="status">{notice}</p>}
  </>
}

function CampaignInfo({ status, live, days }: {
  status: WorkerControl
  live: boolean
  days?: number | null
}) {
  const last = status.lastCommand
  return <details className="actions-info">
    <summary>
      <FiChevronRight />
      <strong>{workerSummary(status, live)}</strong>
      <span className="actions-id" title={status.campaignId ?? undefined}>{status.campaignId}</span>
      {days != null && <span title="Período fora da amostra">OOS <b>{days}d</b></span>}
      <span>Rev <b>{status.revision}</b></span>
    </summary>
    <div>
      <p>Campanha · {status.campaignId || 'Sem identificação'}</p>
      {last && <p>Último comando · {commandLabels[last.action]} · rev {last.revision} · {last.requestId}</p>}
      {status.periodEnd && <p>Fim exclusivo · {status.periodEnd} UTC</p>}
      {status.paperWalletId && !live && <p>Carteira da campanha · {status.paperWalletId}</p>}
    </div>
  </details>
}

function Reset({ research, status, disabled }: {
  research: ResearchSession
  status: WorkerControl
  disabled: boolean
}) {
  const [confirm, setConfirm] = useState(false)
  return confirm ? <div className="actions-confirm" role="group" aria-label="Encerrar campanha"
    onKeyDown={event => {
      if (event.key === 'Escape') {
        event.preventDefault()
        setConfirm(false)
      }
    }}>
    <strong>Encerrar a mineração e impedir novas entradas?</strong>
    <p>{status.campaignId} · rev {status.revision}</p>
    <p>O console abrirá um novo pedido. O histórico e a gestão das posições abertas serão preservados.</p>
    <div className="st-playback">
      <button className="st-action" autoFocus onClick={() => setConfirm(false)}>Cancelar</button>
      <button className="st-action actions-end" disabled={disabled || !research.canReset}
        onClick={() => { setConfirm(false); research.resetFactory() }}>Confirmar encerramento</button>
    </div>
  </div> : <button className="st-action actions-end" disabled={disabled || !research.canReset}
    onClick={() => setConfirm(true)}><FiSquare /> Encerrar campanha</button>
}

function ComponentStatus({ icon, name, state, children }: {
  icon: ReactNode
  name: string
  state: string
  children?: ReactNode
}) {
  return <>
    <strong>{icon}{name}</strong>
    <div className="actions-detail"><State value={state} />{children}</div>
  </>
}

export function OperationPanel({ workers, research, feed }: Controls & { feed: StrategyFeed }) {
  const { status, readError, request, pending, sending } = workers
  const { execution, selectedTarget } = research
  const live = selectedTarget.venue !== 'paper'
  const reset = status?.lastCommand?.action === 'reset' || status?.factory.state === 'resetting'
  const disabled = !status?.available || !!readError || sending || !!pending || research.sending
  const start = campaignStart(status, execution)
  const started = status && researchWorkersStarted(status)
  const signals = status && monitorSignalsOnly(status)
  const pausingMonitor = status?.monitorPaused && status.admission.state === 'pausing'
  const snapshot = !feed.error && status?.campaignId === feed.snapshot?.campaignId ? feed.snapshot : null
  const startButton = <button className="st-action st-action-accent"
    disabled={disabled || start.disabled || (live && execution.busy)}
    onClick={() => request(start.target ? { action: 'start', executionTarget: start.target } : 'start')}>
    <FiPlay /> {start.label}
  </button>
  const monitor = status && <ComponentStatus name="Monitor" icon={<FiActivity />}
    state={!status.monitorPaused ? status.executor.state : status.admission.state === 'blocked' ? 'paused' : 'pausing'}>
    {status.monitorPaused && <span>Serviço · {stateLabels[status.executor.state] ?? status.executor.state}</span>}
    <span>{live && status.admission.state === 'signals_only' ? 'Sinais para o executor'
      : stateLabels[status.admission.state] ?? status.admission.state}</span>
  </ComponentStatus>
  return <>
    {!status && !readError && <p role="status">Consultando o controlador…</p>}
    {status?.available && <section aria-label="Operação da campanha" className="actions-services"
      data-stale={!!readError} aria-live="polite">
      <CampaignInfo status={status} live={live} days={reset ? null : status.researchProfile?.oosDays ?? snapshot?.oosDays} />
      {!reset && <>
        <div className="actions-row">
          <ComponentStatus name="Factory" icon={<FiLayers />} state={status.factory.state}>
            {snapshot?.tested != null && <span>{snapshot.tested.toLocaleString('pt-BR')} {snapshot.tested === 1 ? 'avaliação' : 'avaliações'}</span>}
          </ComponentStatus>
          <div className="st-playback">
            {!started && (!pausingMonitor || status.intent !== 'start') && startButton}
            {status.intent === 'start' && <button className="st-action" disabled={disabled}
              title={signals ? 'Pausa a mineração. O Monitor de sinais continua ativo.' : 'Pausa a mineração e novas entradas Paper.'}
              onClick={() => request('pause')}>
              <FiPause /> Pausar {signals ? 'Factory' : 'Factory + Paper'}
            </button>}
          </div>
        </div>
        {feed.snapshot && status.campaignId && feed.snapshot.campaignId !== status.campaignId &&
          <p className="st-source-note">O Factory ainda exibe outra campanha. Os comandos usam a campanha acima.</p>}
        {status.factory.reason && <p className="st-source-note">{status.factory.reason}</p>}
        {status.campaignId
          ? <MonitorControls workers={workers} disabled={disabled}
              target={selectedTarget}>{monitor}</MonitorControls>
          : <div className="actions-row">{monitor}</div>}
        {status.executor.reason && <p className="st-source-note">Monitor · {status.executor.reason}</p>}
        {status.admission.reason && <p className="st-source-note">Admissão · {status.admission.reason}</p>}
        {live && <div className="actions-row">
          <ComponentStatus name="Executor" icon={<FiCpu />} state={status.liveService?.state ?? 'unknown'}>
            {!readError && start.detail && <span>{start.detail}</span>}
          </ComponentStatus>
          {started && !start.disabled && startButton}
        </div>}
        {!live && start.detail && <p className="st-source-note">{start.detail}</p>}
      </>}
    </section>}
    <div className="actions-tools">
      <ResearchButtons research={research} />
      {status?.available && !reset && <Reset research={research} status={status} disabled={disabled} />}
    </div>
  </>
}
