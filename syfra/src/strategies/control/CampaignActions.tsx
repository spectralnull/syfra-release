import { useId, useState } from 'react'
import {
  FiArrowLeft, FiCalendar, FiCheck, FiDatabase, FiFileText, FiFilm, FiPlay, FiPause,
  FiRotateCcw, FiSkipForward, FiSliders, FiRefreshCw,
} from 'react-icons/fi'
import type { StrategyFeed } from '../data'
import { EvidenceReader } from '../../validation/Evidence'
import { ResearchReceipt } from '../../research/ResearchReceipt'
import { researchStatusLabel } from '../../research/session'
import { describeTarget } from '../../research/target'
import type { ResearchSession, WorkerControls } from '../../research/useResearch'
import type { PaperPortfolio } from '../data/portfolio'
import type { PaperWallets } from '../../execution/contracts'
import { ControllerNotice, OperationPanel, ResearchButtons } from './OperationPanel'
import './control.css'

const tabs = [
  { name: 'Operação', Icon: FiSliders },
  { name: 'Pesquisa', Icon: FiFileText },
  { name: 'Replay', Icon: FiFilm },
]

interface ActionsProps {
  feed: StrategyFeed
  workers: WorkerControls
  research: ResearchSession
  paper: PaperPortfolio | null
  wallets?: PaperWallets | null
}

// The period endpoint uses the default profile, not the current campaign's OOS.
function PaperPeriod({ workers, research }: Pick<ActionsProps, 'workers' | 'research'>) {
  const [confirmed, setConfirmed] = useState('')
  const today = new Date().toISOString().slice(0, 10)
  const start = new Date(Date.parse(today) - 30 * 86_400_000).toISOString().slice(0, 10)
  const wallet = research.selectedTarget.accountId
  const disabled = !wallet || !!research.blocked || research.sending || !!research.execution.readError
  return <details className="actions-period" onToggle={() => setConfirmed('')}>
    <summary><FiCalendar /> Novo período Paper</summary>
    <form className="worker-period" onSubmit={event => {
      event.preventDefault()
      if (disabled || confirmed !== today || new Date().toISOString().slice(0, 10) !== today) return
      workers.request({ periodEnd: today })
      setConfirmed('')
    }}>
      <p>Inicia o perfil padrão do Factory e libera entradas simuladas na carteira {wallet || 'ativa'}.</p>
      <label>
        <input type="checkbox" disabled={disabled} checked={confirmed === today}
          onChange={event => setConfirmed(event.target.checked ? today : '')} />
        Confirmo os 30 dias completos de {start} 00:00 até {today} 00:00 UTC (fim exclusivo).
      </label>
      <button className="st-action" disabled={disabled || confirmed !== today}>Iniciar período Paper</button>
    </form>
  </details>
}

function Playback({ feed, onLocal }: { feed: StrategyFeed; onLocal: () => void }) {
  return <div className="actions-playback">
    <div className="actions-tools">
      <button className="st-action" onClick={onLocal}><FiArrowLeft /> Voltar ao local</button>
      <strong>Replay · dados históricos</strong>
    </div>
    {feed.loading && <p role="status">Carregando gravação…</p>}
    {feed.error && <div className="actions-alert" role="alert">
      {feed.error}
      {feed.canReplay && <button className="st-action" onClick={feed.startReplay}>Tentar novamente</button>}
    </div>}
    {feed.snapshot && <>
      <p>{feed.snapshot.campaignId}</p>
      {feed.eventCount === 0 ? <p role="status">Gravação sem avaliações.</p> : <>
        <div className="actions-progress" role="status">
          <strong>{feed.finished ? 'Concluído' : feed.playing ? 'Reproduzindo' : 'Pausado'}</strong>
          <span>{feed.snapshot.tested} / {feed.eventCount} avaliações</span>
          <span>{feed.snapshot.approved.length} aprovações</span>
          <progress aria-label="Avaliações reproduzidas" max={feed.eventCount} value={feed.snapshot.tested ?? 0} />
        </div>
        <div className="st-playback" role="group" aria-label="Controles do replay">
          <button className="st-action st-action-accent" disabled={feed.finished}
            onClick={feed.playing ? feed.pause : feed.play}>
            {feed.playing ? <FiPause /> : <FiPlay />} {feed.playing ? 'Pausar replay' : 'Continuar'}
          </button>
          <button className="st-action" disabled={feed.finished} onClick={feed.step}>
            <FiSkipForward /> Próxima avaliação
          </button>
          <button className="st-action" disabled={!feed.hasNextApproval} onClick={feed.nextApproval}>
            <FiCheck /> Próxima aprovação
          </button>
          <button className="st-action" onClick={feed.restart}><FiRotateCcw /> Reiniciar</button>
        </div>
      </>}
    </>}
  </div>
}

function ReplaySources({ feed, workers, research }: Pick<ActionsProps, 'feed' | 'workers' | 'research'>) {
  const busy = workers.sending || research.sending
  const control = workers.status
  const changed = control?.lastCommand?.action === 'reset' ||
    (control?.campaignId && control.campaignId !== feed.snapshot?.campaignId)
  const reason = feed.loading ? 'Buscando campanha…' : changed ? 'Aguardando a campanha atual.'
    : !feed.canReplay ? 'Sem avaliações gravadas para esta campanha.' : null
  return <div className="actions-replays">
    <p>O replay altera a visualização de Factory, Monitor e Setup. Os serviços locais continuam operando.</p>
    <div className="actions-row">
      <strong><FiDatabase /> Histórico</strong>
      <span>{reason || feed.snapshot?.campaignId}</span>
      <button className="st-action" onClick={feed.startReplay} disabled={busy || !!reason || !!feed.error}>
        <FiPlay /> Reproduzir campanha
      </button>
    </div>
  </div>
}

export function CampaignActions({ feed, workers, research, paper, wallets }: ActionsProps) {
  const [tab, setTab] = useState(0)
  const id = useId()
  const target = research.selectedTarget
  const destination = describeTarget(target, research.execution)
  const { status } = workers
  // A confirmation or order editor never carries over to another wallet, revision or campaign.
  const context = JSON.stringify([target, status?.campaignId, status?.revision, status?.paperWalletId, status?.monitorPaused])
  const record = research.ticket?.record
  const attention = research.error || research.ticket?.unconfirmed ||
    (record && ['blocked', 'failed', 'unsupported', 'clarification'].includes(record.status))
  if (feed.mode !== 'local') return <div className="st-campaign-actions">
    <div className="actions-body"><Playback feed={feed} onLocal={() => { setTab(0); feed.watchLocal() }} /></div>
  </div>
  return <div className="st-campaign-actions" onKeyDown={event => {
    // Native dialogs handle Escape before the desk's selection and focus shortcuts.
    if ((event.target as Element).closest('dialog[open]')) event.stopPropagation()
  }}>
    <div className="actions-bar">
      <div role="tablist" aria-label="Ações da campanha">
        {tabs.map(({ name, Icon }, index) => (
          <button role="tab" key={name} id={id + index} aria-selected={tab === index}
            aria-controls={id + 'panel' + index} tabIndex={tab === index ? 0 : -1}
            onClick={() => setTab(index)}
            onKeyDown={event => {
              const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End']
              if (!keys.includes(event.key) || event.altKey || event.ctrlKey || event.metaKey) return
              event.preventDefault()
              const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
                : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length
              setTab(next)
              document.getElementById(id + next)?.focus()
            }}>
            <Icon />{name}
            {index === 1 && attention && <b aria-hidden="true">!</b>}
          </button>
        ))}
      </div>
      <span className="actions-target" data-live={target.venue !== 'paper'} title={destination}>{destination}</span>
    </div>
    {tabs.map(({ name }, index) => <div key={name} className="actions-body"
      id={id + 'panel' + index} role="tabpanel" aria-labelledby={id + index} hidden={tab !== index}>
      {tab === index && <>
        <ControllerNotice workers={workers} research={research} />
        {feed.error && feed.error !== workers.readError && <div className="actions-alert" role="status">
          {feed.error}
          <button className="st-action" onClick={feed.watchLocal}><FiRefreshCw /> Atualizar dados</button>
        </div>}
        {index === 0 && <>
          {attention && <button className="worker-link" onClick={() => setTab(1)}>
            Pesquisa · {record && record.status !== 'accepted' ? researchStatusLabel(record) : 'Verificar pedido'} →
          </button>}
          <OperationPanel key={context} workers={workers} research={research} feed={feed} />
        </>}
        {index === 1 && <>
          <div className="actions-tools">
            <ResearchButtons research={research} />
            <EvidenceReader />
          </div>
          {target.venue === 'paper' && status?.available && status.lastCommand?.action !== 'reset' &&
            <PaperPeriod key={context} workers={workers} research={research} />}
          {research.ticket
            ? <ResearchReceipt session={research} workers={workers} paper={paper} wallets={wallets} />
            : <p role="status">{research.error || 'Nenhum pedido de pesquisa neste destino.'}</p>}
        </>}
        {index === 2 && <ReplaySources feed={feed} workers={workers} research={research} />}
      </>}
    </div>)}
  </div>
}
