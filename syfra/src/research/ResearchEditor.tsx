import { useEffect, useRef, useState } from 'react'
import {
  FiArrowUpRight, FiCheck, FiChevronDown, FiEdit3, FiFileText, FiFolder, FiMinus,
  FiPlus, FiSettings, FiTerminal, FiX,
} from 'react-icons/fi'
import {
  canRetryResearch,
  interpreting,
  researchAnswerBytes,
  researchTextBytes,
  researchStatusLabel,
} from './session'
import type { ResearchSession } from './useResearch'
import {
  nativePaperExample, sweepV6BingxExample, sweepV6Example, mssResearchExample, occPaperExample,
  paperResearchExample, researchExample, smaPaperExample, stockPaperExample, tradfiPaperExample,
} from './example'
import { StockFields, stockClause } from './StockFields'
import mixedPaperExample from '../../docs/exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt?raw'
import { StockStudies } from './StockReport'
import { RoiExitFields, roiClause } from './RoiExitFields'
import { PaperExecutionFields, paperClause } from './PaperExecutionFields'
import { conflictingDestination, describeTarget, requestTarget } from './target'
import { venueName } from '../execution/presentation'
import { ResearchLiveControls } from './ResearchLiveControls'
import { MssBingxTerms, OmexStudyResult, RequestedMargin, ResearchProfileDetails } from './ResearchReceipt'
import { DatabankPortfolio, isPortfolioText } from './DatabankPortfolio'
import { SavedCampaigns } from './SavedCampaigns'
import { describeAgent, requestAgentSettings } from './agentSettings'
import { mssPreset, omexStructurePreset, type ResearchAgent, type ResearchTarget } from './contract'
import './research.css'

function DraftAgent({ onSettings }: { onSettings: () => void }) {
  const [agent, setAgent] = useState<ResearchAgent | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const ctl = new AbortController()
    requestAgentSettings(ctl.signal)
      .then(settings => { if (!ctl.signal.aborted) setAgent(settings.config) })
      .catch(() => { if (!ctl.signal.aborted) setFailed(true) })
    return () => ctl.abort()
  }, [])
  return <button className="research-agent" type="button" onClick={onSettings} title="Configurar agente e MCP">
    <FiSettings aria-hidden="true" />
    {agent ? describeAgent(agent) : failed ? 'Consultar agente em Settings' : 'Consultando agente…'}
  </button>
}

type DraftProps = {
  draft: string
  target: ResearchTarget
  apply: (text: string) => void
}

function ExamplePicker({ draft, target, apply }: DraftProps) {
  const [replacing, setReplacing] = useState(false)
  const [sample, setSample] = useState('15m')
  const paper = target.venue === 'paper'
  const mssVenue = target.venue === 'bybit' ? null : target.venue
  const currentSample = paper || ((sample === 'mss' || sample === 'v6') && mssVenue) ? sample : '15m'
  const example = currentSample === 'mss' && mssVenue ? mssResearchExample(mssVenue)
    : paper && currentSample === 'mixed' ? mixedPaperExample.replace(/^\/pesquisa\s+/, '').trimEnd()
    : paper && currentSample === 'tradfi' ? tradfiPaperExample
    : paper && currentSample === 'stock' ? stockPaperExample
    : currentSample === 'v6' ? (paper ? sweepV6Example : sweepV6BingxExample)
    : paper && currentSample === 'occ' ? occPaperExample(target.accountId)
    : paper && currentSample === 'native' ? nativePaperExample
    : !paper ? researchExample : currentSample === 'sma' ? smaPaperExample(target.accountId)
    : paperResearchExample(target.accountId, currentSample === '2h' ? '2h' : '15m')

  useEffect(() => setReplacing(false), [draft])
  if (replacing) return (
    <div className="research-examples" role="group" aria-label="Confirmar substituição"
      onKeyDown={event => {
        if (event.key === 'Escape') {
          event.stopPropagation()
          setReplacing(false)
        }
      }}>
      <span>Substituir o rascunho pelo exemplo?</span>
      <button type="button" className="st-action" autoFocus onClick={() => setReplacing(false)}>Cancelar</button>
      <button type="button" className="st-action st-action-accent" onClick={() => {
        setReplacing(false)
        apply(example)
      }}>Substituir</button>
    </div>
  )
  return (
    <div className="research-examples">
      {mssVenue ? <label><span>Exemplo</span>
        <select aria-label="Exemplo de pesquisa" value={currentSample} onChange={event => setSample(event.currentTarget.value)}>
          <option value="15m">Liquidity Sweep · 15m</option>
          <option value="v6">{paper ? 'Sweep V6-A · 15m' : 'Sweep V6-A · BingX · 15m'}</option>
          {paper && <option value="mixed">Sweep V6-A · Cripto + ações · Paper Bybit · 2.000 USDT</option>}
          {paper && <option value="tradfi">Perpétuos TradFi · BingX → Paper BingX</option>}
          {paper && <option value="stock">Perpétuos de ações · Bybit → Paper BingX</option>}
          {paper && <option value="2h">Liquidity Sweep · 2h</option>}
          {paper && <option value="sma">SMA Crossover · 2h</option>}
          {paper && <option value="occ">OCC EMA V1 · 15m · Stop and Reverse</option>}
          {paper && <option value="native">Catálogo AlgoMaker · Supertrend</option>}
          <option value="mss">Market Structure Shift Independente · 15m</option>
        </select>
      </label> : <span>Exemplo · Liquidity Sweep · 15m</span>}
      <button type="button" className="st-action" disabled={draft === example}
        onClick={() => draft ? setReplacing(true) : apply(example)}>
        <FiPlus aria-hidden="true" /> Usar exemplo
      </button>
    </div>
  )
}

function DraftTools({ draft, target, apply }: DraftProps) {
  const [panel, setPanel] = useState('')
  const fields = useRef<HTMLDivElement>(null)
  const canonicalSma = /\bsma[ _-]+crossover\b|sma_crossover_long_rsima/i.test(draft)
  const canonicalMss = /\bmarket_structure_shift\b|\b(?:market structure shift|mss) independente\b/i.test(draft)
  const occ = /\bocc\b|\bqi_occ_ema\b|\bopen_close_cross_ema_15m\b/i.test(draft)
  const composed = /catálogo nativo|algomaker\.native|stop and reverse|saída por sinal/i.test(draft)
  const stocks = stockClause(draft)
  const roi = roiClause(draft)
  const paper = paperClause(draft)
  function insert(text: string) {
    setPanel('')
    apply(text)
  }
  const tools = [
    { id: 'stocks', name: 'Perpétuos TradFi', clause: stocks,
      form: <StockFields draft={draft} target={target} apply={insert} /> },
    !canonicalSma && { id: 'roi', name: 'Take Profit · ROI', clause: roi,
      form: <RoiExitFields key={roi} draft={draft} apply={insert} /> },
    target.venue === 'paper' && !canonicalSma && !canonicalMss && !occ && !composed &&
      { id: 'paper', name: 'Ordens e alvo do Paper', clause: paper,
        form: <PaperExecutionFields key={paper} draft={draft} apply={insert} /> },
  ].filter(tool => !!tool)
  const active = tools.find(tool => tool.id === panel)
  useEffect(() => {
    if (!panel) return
    fields.current?.querySelector<HTMLElement>('select, input')?.focus({ preventScroll: true })
    fields.current?.scrollIntoView({ block: 'nearest' })
  }, [panel])
  return <div className="research-inserts" onKeyDown={event => {
    if (event.key === 'Escape' && active && !event.nativeEvent.isComposing) {
      event.stopPropagation()
      setPanel('')
      event.currentTarget.querySelector<HTMLButtonElement>('[aria-expanded="true"]')?.focus()
    }
  }}>
    <div className="research-tools" role="group" aria-label="Ajustes do texto">
      {tools.map(tool => <button type="button" key={tool.id} aria-expanded={active === tool}
        aria-controls="research-fields" onClick={() => setPanel(active === tool ? '' : tool.id)}>
        {tool.clause && <><FiCheck aria-hidden="true" /><span className="sr-only">No texto · </span></>}
        {tool.name} <FiChevronDown aria-hidden="true" />
      </button>)}
    </div>
    <div className="research-paper-options" id="research-fields" ref={fields} hidden={!active}>
      {active?.form}
    </div>
  </div>
}

export function ResearchEditor({
  session: s,
  onClose,
  onMinimize,
  onSubmit,
  onLocal,
  onSettings,
}: {
  session: ResearchSession
  onClose: () => void
  onMinimize: () => void
  onSubmit: () => void
  onLocal?: () => void
  onSettings: (section?: 'research') => void
}) {
  const area = useRef<HTMLTextAreaElement>(null)
  const caret = useRef<'start' | 'end' | null>(null)
  const [exampleRevision, setExampleRevision] = useState(0)
  const frame = useRef<HTMLDivElement>(null)
  const record = s.ticket?.record
  const writing = s.editor === 'new'
  const portfolio = writing && isPortfolioText(s.draft)
  const saved = s.editor === 'saved'
  const conflict = !writing && !saved && conflictingDestination(record)
  const study = !writing && record?.profile?.preset === omexStructurePreset
  const mssRequest = !writing && record?.profile?.preset === mssPreset
  const stockRequest = !writing && record?.profile?.intent === 'start_research_and_paper' && record.profile.stockUniverse
  const studySummary = study ? record.receipt?.omexStudy : undefined
  const target = writing
    ? s.selectedTarget
    : requestTarget(record, s.ticket?.submission.target)
  const targetLabel = writing
    ? 'Destino'
    : !conflict && (record?.target || record?.status === 'accepted')
      ? 'Destino do pedido'
      : 'Seleção original'
  const answer = !writing && !saved && record?.status === 'clarification' && !s.ticket?.unconfirmed
  const retry =
    !writing && !conflict &&
    (s.ticket?.unconfirmed || canRetryResearch(record?.status))
  const editing = writing || answer
  const busy = s.sending || (!writing && interpreting(record?.status) && !s.ticket?.unconfirmed)
  const byteLimit = answer ? researchAnswerBytes : researchTextBytes
  const byteCount = editing ? new TextEncoder().encode(s.draft).length : 0
  const tooLong = byteCount > byteLimit
  const canSubmit = !portfolio && !conflict && !tooLong && !busy && !s.blocked && ((editing && !!s.draft.trim()) || retry)
  function apply(text: string, replace = false) {
    // A new example replaces the thesis, including any unapplied form choices.
    if (replace) setExampleRevision(value => value + 1)
    caret.current = replace ? 'start' : 'end'
    s.setDraft(text)
  }
  useEffect(() => {
    const node = area.current
    if (!node || !caret.current) return
    const start = caret.current === 'start'
    caret.current = null
    node.focus()
    const cursor = start ? 0 : node.value.length
    node.setSelectionRange(cursor, cursor)
    node.scrollTop = start ? 0 : node.scrollHeight
  }, [s.draft])
  useEffect(() => {
    if (editing) {
      const node = area.current
      node?.focus()
      node?.setSelectionRange(node.value.length, node.value.length)
    } else frame.current?.focus()
  }, [editing, s.editor])
  const { minimize } = s
  useEffect(() => {
    // The title bars and canvas also accept pointer gestures that keep DOM focus.
    const yieldToPointer = (event: PointerEvent) => {
      if (event.target instanceof Node && !frame.current?.contains(event.target)) minimize()
    }
    document.addEventListener('pointerdown', yieldToPointer, true)
    return () => document.removeEventListener('pointerdown', yieldToPointer, true)
  }, [minimize])
  return (
    <div
      className="research-console"
      data-compose={writing && !portfolio && !s.cpuWarning}
      role="dialog"
      aria-label="Console de pesquisa"
      tabIndex={-1}
      ref={frame}
      onBlur={(event) => {
        if (
          event.relatedTarget instanceof Node &&
          !event.currentTarget.contains(event.relatedTarget)
        )
          minimize()
      }}
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing) return
        if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          onClose()
        }
      }}
    >
      <div className="research-editor-title">
        <FiTerminal />
        <strong>/pesquisa</strong>
        <span data-live={target?.venue !== 'paper' && !saved && !portfolio && !study}>
          {portfolio ? 'Databank · simulação isolada' : saved ? '' : study ? 'Estudo histórico' : mssRequest && target?.venue === 'paper'
            ? s.mssPaperWalletId ? 'Paper · ordens simuladas · ' + s.mssPaperWalletId : 'Paper · backtest e sinais de referência' : target
            ? targetLabel + ' · ' + describeTarget(target, s.execution)
            : 'Consultando destino do pedido…'}
        </span>
        <div className="research-title-actions">
          <button
            type="button"
            aria-label="Minimizar pesquisa"
            title="Minimizar pesquisa"
            onClick={onMinimize}
          >
            <FiMinus />
          </button>
          <button
            type="button"
            aria-label="Fechar editor de pesquisa"
            title="Fechar editor de pesquisa"
            onClick={onClose}
          >
            <FiX />
          </button>
        </div>
      </div>
      {!s.cpuWarning && <div className="research-nav">
        <div role="group" aria-label="Seções de pesquisa">
          <button type="button" aria-pressed={writing} disabled={s.sending} onClick={() => !writing && s.open('')}>
            <FiEdit3 aria-hidden="true" /> Nova pesquisa
          </button>
          {s.ticket && <button type="button" aria-pressed={!writing && !saved} disabled={s.sending}
            onClick={() => (writing || saved) && s.review()}>
            <FiFileText aria-hidden="true" /> Pedido atual
          </button>}
          <button type="button" aria-pressed={saved} disabled={s.sending} onClick={() => !saved && s.showSaved()}>
            <FiFolder aria-hidden="true" /> Campanhas salvas
          </button>
        </div>
        {writing && !portfolio && <DraftAgent onSettings={() => { onMinimize(); onSettings('research') }} />}
      </div>}
      <div className="research-editor-body" key={s.editor}>
        {s.cpuWarning ? <section className="worker-period" role="alertdialog" aria-label="Confirmar uso de CPU">
          <strong>Outra conta tem uma campanha em atividade</strong>
          <ul>{s.cpuWarning.campaigns.map(item =>
            <li key={[item.venue, item.environment, item.accountId].join('/')}>
              {venueName(item.venue)} · {item.accountId} · {item.environment} · {item.cores === null
                ? 'número de CPUs não informado' : `${item.cores} CPU${item.cores === 1 ? '' : 's'} configurada${item.cores === 1 ? '' : 's'} no Factory`}
            </li>)}</ul>
          <p>Revise a quantidade de CPUs pedida para esta pesquisa. Deseja prosseguir com a distribuição escolhida?</p>
          <div className="research-editor-buttons">
            <button type="button" className="st-action st-action-accent"
              onClick={() => s.cpuWarning?.decide(true)}>Prosseguir com a pesquisa</button>
            <button type="button" className="st-action" autoFocus
              onClick={() => s.cpuWarning?.decide(false)}>Voltar e revisar</button>
          </div>
        </section> : <>
        {saved && <SavedCampaigns session={s} />}
        {!writing && !saved && (
          <div className="research-reply" role="status">
            <strong>
              {s.sending
                ? 'Enviando pedido…'
                : record
                  ? s.ticket?.submission.saved && record.status === 'interpreting' ? 'Restaurando campanha' : researchStatusLabel(record)
                  : 'Aguardando recibo'}
            </strong>
            {s.receiptMessage && <p>{s.receiptMessage}</p>}
            {record?.agent && <small>Agente · {describeAgent(record.agent)}</small>}
            {record?.marginPerSlotUsdt && <small>Margem por posição solicitada · <RequestedMargin record={record} /></small>}
            {s.ticket && (
              <details className="research-sent">
                <summary>Texto enviado</summary>
                <pre>{s.ticket.submission.text}</pre>
                {s.ticket.submission.answer && <p>Resposta · {s.ticket.submission.answer}</p>}
              </details>
            )}
            {record?.receipt && (
              <small>
                Recibo · rev {record.receipt.revision} · {record.receipt.requestId}
              </small>
            )}
            {studySummary && record && <OmexStudyResult summary={studySummary} requestId={record.requestId} />}
            <StockStudies studies={record?.stockStudies} />
            {(mssRequest || stockRequest) && record && <>
              <ResearchProfileDetails record={record} />
              <MssBingxTerms record={record} />
            </>}
          </div>
        )}
        {writing && !portfolio && target && <ExamplePicker draft={s.draft} target={target}
          apply={text => apply(text, true)} />}
        {editing && (
          <label className="research-text">
            <span>
              {answer ? 'Resposta ao agente' : portfolio ? 'Databank' : 'Tese de pesquisa'}
              <small data-exceeded={tooLong}>{byteCount.toLocaleString('pt-BR')} / {byteLimit.toLocaleString('pt-BR')} bytes</small>
            </span>
            <textarea
              ref={area}
              spellCheck={false}
              value={s.draft}
              aria-label={answer ? 'Resposta ao agente de pesquisa' : 'Configuração da pesquisa'}
              aria-invalid={tooLong}
              placeholder={answer ? 'Sua resposta…' : 'Descreva o mercado, o período e as regras de entrada e saída ou use um exemplo para começar.'}
              rows={answer ? 3 : portfolio ? 4 : 12}
              onChange={(event) => s.setDraft(event.currentTarget.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  if (!event.repeat && portfolio) frame.current?.querySelector<HTMLButtonElement>('[data-alg-preview]')?.click()
                  else if (!event.repeat && canSubmit) onSubmit()
                }
              }}
            />
          </label>
        )}
        {writing && !portfolio && target &&
          <DraftTools key={exampleRevision} draft={s.draft} target={target} apply={apply} />}
        {portfolio && <DatabankPortfolio key={s.draft} text={s.draft} />}
        {!portfolio && target && !saved && !study && !conflict && (
          <ResearchLiveControls
            session={s}
            target={target}
            composing={writing}
            onSettings={onSettings}
          />
        )}
        </>}
      </div>
      {!s.cpuWarning && (tooLong || s.error || (writing && s.redirectTarget) || s.blocked) &&
      <div className="research-notices">
        {tooLong && (
          <p className="research-notice" role="status">
            Reduza o texto a {byteLimit.toLocaleString('pt-BR')} bytes UTF-8.
          </p>
        )}
        {s.error && (
          <p className="research-notice" role="status">
            {s.error}
          </p>
        )}
        {writing && s.redirectTarget && <div className="research-notice" role="status">
          O destino no texto é diferente da conta selecionada. Confira a conta antes de enviar.
          <button type="button" className="worker-link" onClick={s.reviewDestination}>
            Revisar em {describeTarget(s.redirectTarget, s.execution)}
          </button>
        </div>}
        {s.blocked && (
          <p className="research-notice" role="status">
            {s.blocked}
            {onLocal && (
              <>
                {' '}
                <button className="worker-link" onClick={onLocal}>
                  Voltar a Local
                </button>
              </>
            )}
          </p>
        )}
      </div>}
      {!s.cpuWarning && !portfolio && !saved && (editing || retry) && (
        <div className="research-submit">
          {editing && <small><kbd>Enter</kbd> envia · <kbd>Shift+Enter</kbd> nova linha</small>}
          <button type="button" className="st-action st-action-accent" disabled={!canSubmit} onClick={onSubmit}>
            <FiArrowUpRight />
            {writing
              ? 'Enviar pesquisa'
              : answer
                ? 'Responder'
                : s.ticket?.unconfirmed
                  ? 'Repetir envio'
                  : record?.status === 'unsupported' ? 'Reavaliar pedido' : 'Retomar pedido'}
          </button>
        </div>
      )}
    </div>
  )
}
