import { useState, type ReactNode } from 'react'
import { FiPause, FiPlay, FiSliders } from 'react-icons/fi'
import type { WorkerControls } from '../../research/useResearch'
import { mssPreset, smaPreset, type ResearchTarget } from '../../research/contract'
import {
  describeBingxProtection, describeLeg, isBingxProtection, isMonitorLeg, monitorOrderLabels,
  type BingxProtection, type MonitorLeg, type MonitorOrderMode,
} from './monitorMethods'

type LegDraft = { mode: MonitorOrderMode | ''; expiry: string; attempts: string }
type ProtectionDraft = {
  enabled: boolean
  stop: BingxProtection['stop']['mode']
  stopValue: string
  target: BingxProtection['target']['mode']
  targetValue: string
}

function protectionDraft(protection?: BingxProtection): ProtectionDraft {
  const stop = protection?.stop
  return {
    enabled: Boolean(protection),
    stop: stop?.mode ?? 'sweep',
    stopValue: stop && 'multiple' in stop ? String(stop.multiple) : '',
    target: protection?.target.mode ?? 'rr',
    targetValue: String(protection?.target.multiple ?? 3),
  }
}

function ProtectionFields({ draft, onChange }: {
  draft: ProtectionDraft
  onChange: (value: ProtectionDraft) => void
}) {
  return <fieldset className="monitor-leg monitor-protection">
    <legend>Proteção live · BingX</legend>
    <label className="monitor-protection-toggle">
      <input type="checkbox" checked={draft.enabled}
        onChange={event => onChange({ ...draft, enabled: event.target.checked })} />
      Personalizar Stop Loss e Take Profit
    </label>
    {draft.enabled && <>
      <label>Stop Loss
        <select value={draft.stop}
          onChange={event => onChange({ ...draft, stop: event.target.value as ProtectionDraft['stop'], stopValue: '' })}>
          <option value="sweep">Extremo do candle de sweep</option>
          <option value="rr">Risco/retorno</option>
          <option value="atr">Múltiplo de ATR14</option>
          <option value="roi">Perda por ROI (%)</option>
        </select>
      </label>
      {draft.stop !== 'sweep' && <label>{
        draft.stop === 'rr' ? 'Razão alvo/stop' : draft.stop === 'atr' ? 'Distância do stop (× ATR14)' : 'Perda no stop (%)'
      }
        <input required type="number" min="0" step="any" value={draft.stopValue}
          onChange={event => onChange({ ...draft, stopValue: event.target.value })} />
      </label>}
      <label>Take Profit
        <select value={draft.target}
          onChange={event => onChange({ ...draft, target: event.target.value as ProtectionDraft['target'], targetValue: '' })}>
          <option value="rr">Risco/retorno</option>
          <option value="atr">Múltiplo de ATR14</option>
          <option value="roi">Ganho por ROI (%)</option>
        </select>
      </label>
      <label>{
        draft.target === 'rr' ? 'Alvo (R)' : draft.target === 'atr' ? 'Distância do alvo (× ATR14)' : 'Ganho no alvo (%)'
      }<input required type="number" min="0" step="any" value={draft.targetValue}
          onChange={event => onChange({ ...draft, targetValue: event.target.value })} />
      </label>
      <p className="st-source-note">A BingX recebe o stop a mercado junto da entrada. Para ATR, ROI ou risco/retorno, o stop usa o preço de referência da ordem no envio. O alvo usa o preço médio executado e o método de Take Profit escolhido.</p>
      {draft.stop === 'rr' && <p className="st-source-note">
        {draft.target === 'rr' ? 'Selecione um alvo por ATR ou ROI para usar risco/retorno no stop.' :
          'A distância do stop é a distância planejada do alvo dividida pela razão escolhida.'}
      </p>}
      {(draft.stop === 'atr' || draft.target === 'atr') &&
        <p className="st-source-note">ATR14 calculado em candles fechados de 15 min da Bybit.</p>}
      {(draft.stop === 'roi' || draft.target === 'roi') &&
        <p className="st-source-note">ROI bruto sobre a margem, com a alavancagem do contrato, antes de taxas e funding.</p>}
    </>}
  </fieldset>
}

function draftOf(leg?: MonitorLeg): LegDraft {
  return {
    mode: leg?.mode ?? '',
    expiry: leg && 'expirySeconds' in leg ? String(leg.expirySeconds) : '',
    attempts: leg && 'maxAttempts' in leg ? String(leg.maxAttempts) : '',
  }
}

function readLeg({ mode, expiry, attempts }: LegDraft): MonitorLeg | null {
  let leg
  if (mode === 'chase_continuous')
    leg = { mode, expirySeconds: Number(expiry), maxAttempts: Number(attempts) }
  else if (mode === 'chase_once') leg = { mode, expirySeconds: Number(expiry) }
  else leg = { mode }
  return isMonitorLeg(leg) ? leg : null
}

function LegFields({ name, leg, onChange, disableMarket, bingx }: {
  bingx?: boolean
  disableMarket?: boolean
  name: string
  leg: LegDraft
  onChange: (leg: LegDraft) => void
}) {
  const chase = leg.mode === 'chase_once' || leg.mode === 'chase_continuous'
  return <fieldset className="monitor-leg">
    <legend>{name}</legend>
    {bingx ? <>
      <label>Order Type
        <select value={leg.mode === 'market' || !leg.mode ? leg.mode : 'limit'}
          onChange={event => onChange({ ...leg, mode: event.target.value === 'limit' ? 'ioc' : event.target.value as LegDraft['mode'] })}>
          <option value="">Selecionar método…</option>
          <option value="market">Market · a mercado</option>
          <option value="limit">Limit · preço limite</option>
        </select>
      </label>
      {leg.mode && leg.mode !== 'market' && <label>Time in Force
        <select value={chase ? 'limit_gtc' : leg.mode} onChange={event => onChange({ ...leg, mode: event.target.value as LegDraft['mode'] })}>
          <option value="ioc">IOC · cancela o saldo</option>
          <option value="limit_gtc">GTC · mantém no livro</option>
          <option value="fok">FOK · tudo ou nada imediato</option>
        </select>
      </label>}
      {(chase || leg.mode === 'limit_gtc') && <label>Ajuste de preço
        <select value={leg.mode} onChange={event => onChange({ ...leg, mode: event.target.value as LegDraft['mode'] })}>
          <option value="limit_gtc">Preço fixo</option>
          <option value="chase_once">Chase único</option>
          <option value="chase_continuous">Chase contínuo</option>
        </select>
      </label>}
    </> : <label>Método
      <select value={leg.mode} onChange={event => onChange({ ...leg, mode: event.target.value as LegDraft['mode'] })}>
        <option value="">Selecionar método…</option>
        {Object.entries(monitorOrderLabels).filter(([mode]) => mode !== 'fok').map(([mode, label]) => <option key={mode} value={mode} disabled={disableMarket && mode === 'market'}>{label}</option>)}
      </select>
    </label>}
    {leg.mode === 'chase_continuous' && <label>Máximo de reajustes
      <input required type="number" min="1" step="1" value={leg.attempts}
        onChange={event => onChange({ ...leg, attempts: event.target.value })} />
    </label>}
    {chase && <label>Espera após o último reajuste (s)
      <input required type="number" min="1" step="1" value={leg.expiry}
        onChange={event => onChange({ ...leg, expiry: event.target.value })} />
    </label>}
  </fieldset>
}

export function MonitorControls({ workers, disabled, target, children }: {
  children?: ReactNode
  workers: WorkerControls
  disabled: boolean
  target: ResearchTarget
}) {
  const { status, request } = workers
  const selectedWallet = target.venue === 'paper' ? target.accountId : undefined
  const [edit, setEdit] = useState(false)
  const policy = status?.monitorExecution
  const [entry, setEntry] = useState(() => draftOf(policy?.entry))
  const [exit, setExit] = useState(() => draftOf(policy?.exit))
  const [protection, setProtection] = useState(() => protectionDraft(policy?.protection))
  if (!status?.campaignId || !status.available) return null
  const campaignId = status.campaignId
  const paused = status.monitorPaused === true
  const reversal = status.researchProfile?.exitMode === 'stop_and_reverse'
  const signalExit = status.researchProfile?.exitMode === 'signal_exit'
  const fixedExecution = reversal || signalExit || status.researchProfile?.preset === smaPreset
  const mssPaper = !!selectedWallet && status.researchProfile?.preset === mssPreset
  const paperActivation = mssPaper && status.mssPaperExecution === false
    ? `Ao salvar os métodos e retomar, o Monitor simula novas ordens MSS na carteira ${selectedWallet}.` : null
  const walletMatches = selectedWallet === undefined ||
    Boolean(status.paperWalletId && status.paperWalletId === selectedWallet)
  const supported = status.monitorControlSupported === true && walletMatches
  const bybitBracket = target.venue === 'bybit' && status.liveService?.bybitBracket === true
  const bingxProtection = target.venue === 'bingx' && status.liveService?.bingxProtection === true
  const orderTypes = target.venue === 'bingx' && status.liveService?.bingxOrderTypes === true
  const missingFokSupport = !orderTypes && (policy?.entry.mode === 'fok' || policy?.exit.mode === 'fok')
  const missingProtectionSupport = Boolean(policy?.protection && !bingxProtection)
  const entryLeg = readLeg(entry)
  const exitLeg = readLeg(exit)
  const protect = bingxProtection && protection.enabled
  const customProtection = {
    stop: protection.stop === 'sweep' ? { mode: 'sweep' } :
      { mode: protection.stop, multiple: Number(protection.stopValue) },
    target: { mode: protection.target, multiple: Number(protection.targetValue) },
  }
  const canSave = entryLeg && exitLeg && !disabled && !missingProtectionSupport && !missingFokSupport &&
    (orderTypes || (entry.mode !== 'fok' && exit.mode !== 'fok')) &&
    !(bybitBracket && entry.mode === 'market') && (!protect || isBingxProtection(customProtection))
  return <section className="monitor-controls" aria-label="Monitor da campanha">
    <div className="actions-row">
      {children}
      <div className="st-playback">
        <button className="st-action" disabled={disabled || !supported || edit || (paused && (missingProtectionSupport || missingFokSupport))}
          onClick={() => request({ action: paused ? 'resume-monitor' : 'pause-monitor', campaignId })}>
          {paused ? <FiPlay /> : <FiPause />} {paused ? 'Retomar Monitor' : 'Pausar Monitor'}
        </button>
        {supported && paused && !fixedExecution && !edit && <button className="st-action" disabled={disabled || missingProtectionSupport || missingFokSupport} onClick={() => {
          setEntry(draftOf(policy?.entry))
          setExit(draftOf(policy?.exit))
          setProtection(protectionDraft(policy?.protection))
          setEdit(true)
        }}><FiSliders /> Alterar entrada e saída</button>}
      </div>
    </div>
    {supported && paused && fixedExecution && <span className="st-source-note">{reversal
      ? 'Stop and Reverse a mercado na carteira Paper original · nova admissão após confirmar a saída'
      : signalExit ? 'Saída por sinal na carteira Paper original · sem reentrada no mesmo candle'
      : 'SMA 1.0.0 · execução e proteção vinculadas à aprovação'}</span>}
    {supported && policy && !edit && <span className="st-source-note">
      Entrada · {describeLeg(policy.entry)} / Saída · {describeLeg(policy.exit)}
    </span>}
    {supported && policy?.protection && !edit && <span className="st-source-note">
      {describeBingxProtection(policy.protection)}
    </span>}
    {supported && paused && missingFokSupport && <p className="st-source-note">
      Aguarde o executor da BingX reconhecer Limit FOK para retomar o Monitor.
    </p>}
    {supported && paused && missingProtectionSupport && <p className="st-source-note">
      Aguarde o executor da BingX reconhecer a proteção salva para editar os métodos e retomar o Monitor.
    </p>}
    {supported && paused && !edit && paperActivation && <p className="st-source-note">{paperActivation}</p>}
    {!supported && <p className="st-source-note">{!walletMatches && status.paperWalletId
      ? 'Selecione a carteira Paper da campanha · ' + status.paperWalletId
      : 'Pausa indisponível. Confira o destino da campanha e o heartbeat dos workers atualizados.'}</p>}
    {paused && status.intent === 'pause' && <p className="st-source-note">A campanha também está pausada. Retome-a para admitir novas entradas.</p>}
    {supported && paused && !fixedExecution && edit && <form className="monitor-editor" onSubmit={e => {
      e.preventDefault()
      if (canSave && entryLeg && exitLeg) {
        const protectionFields = protect && isBingxProtection(customProtection) ? { protection: customProtection } : {}
        request({ action: 'configure-monitor', campaignId,
          monitorExecution: { entry: entryLeg, exit: exitLeg, ...protectionFields } })
      }
    }}>
      <LegFields bingx={orderTypes} name="Entrada" disableMarket={bybitBracket} leg={entry} onChange={setEntry} />
      <LegFields bingx={orderTypes} name={protect ? 'Execução do Take Profit' : 'Saída por tempo ou alvo'} leg={exit} onChange={setExit} />
      {bingxProtection && <ProtectionFields draft={protection} onChange={setProtection} />}
      {orderTypes && (entry.mode === 'limit_gtc' || entry.mode.startsWith('chase_')) && <p className="st-source-note">
        O Monitor solicita o cancelamento do saldo da entrada ao vencer o sinal.
      </p>}
      {orderTypes && (exit.mode === 'fok' || exit.mode === 'ioc') && <p className="st-source-note">
        Uma saída imediata pode deixar saldo em posição. Confira os fills em Executions.
      </p>}
      {bybitBracket && <p className="st-source-note">Bybit 3R exige entrada limite para combinar stop anexado e teto de slippage.</p>}
      {(entry.mode.startsWith('chase_') || exit.mode.startsWith('chase_')) && <p className="st-source-note">
        A espera começa no envio e renova a cada reajuste. A entrada também respeita o prazo do sinal.
      </p>}
      <p className="st-source-note">{paperActivation ?? (mssPaper
        ? 'Os métodos valem para as próximas entradas e saídas por tempo após a retomada.'
        : protect ? 'Proteção válida para novas posições após a retomada. O Factory continua exibindo os resultados do perfil original.'
          : 'Válido para novas posições após a retomada. O stop de proteção segue a regra da campanha.')}</p>
      {protect && !isBingxProtection(customProtection) && !(protection.stop === 'rr' && protection.target === 'rr') &&
        <p className="st-source-note" role="status">Preencha a proteção com valores maiores que zero.</p>}
      <div className="st-playback">
        <button className="st-action st-action-accent" disabled={!canSave}>Salvar métodos</button>
        <button className="st-action" type="button" disabled={workers.sending} onClick={() => setEdit(false)}>Voltar</button>
      </div>
    </form>}
  </section>
}
