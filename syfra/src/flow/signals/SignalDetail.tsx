import { reversalSummary } from '../../strategies/data/portfolio'
import { Fragment } from 'react'
import { useSignalDetail } from './useSignalTape'
import { StockRouteDetails } from '../../research/StockReport'
import { stockRoute, stockVenue } from '../../research/stockUniverse'
import { formatSpreadBps } from '../../execution/presentation'
import type { ExecutionOutcome, SideReceipt, SignalDestination, SignalEvent } from './types'

const translatedReasons: Record<string, string> = {
  stock_session_closed: 'Sessão do perpétuo fechada na fonte.',
  stock_session_unknown: 'Calendário do perpétuo indisponível para este fechamento.',
  stock_listing_revision_changed: 'A revisão do contrato diverge da seleção da campanha.',
  'sma long setup absent': 'Candle avaliado sem setup de compra.',
  'long only strategy': 'Esta estratégia opera somente comprada.',
  'insufficient sma warmup': 'Histórico insuficiente para o aquecimento da SMA Crossover.',
  'missing or invalid ohlcv': 'Dados OHLCV ausentes ou inválidos.',
  'incomplete contiguous 2h history': 'O histórico de 2h contém lacunas.',
  'candle still open': 'O candle de 2h ainda está aberto.',
  'incorrect sma candle market': 'O candle pertence a outro mercado.',
  'sma history unavailable by deadline': 'O histórico de 2h estava indisponível no prazo de admissão.',
  'no mss pulse': 'Candle avaliado sem pulso MSS para este lado.',
  'bullish mss': 'Pulso MSS de compra confirmado no fechamento.',
  'bearish mss': 'Pulso MSS de venda confirmado no fechamento.',
  'mss indicator invalid': 'O indicador MSS não produziu uma leitura válida neste fechamento.',
  'mss history unavailable': 'Histórico de candles indisponível para avaliar o MSS.',
  'mss history unavailable by deadline': 'O histórico de 15m estava indisponível no prazo da decisão.',
  'mss bar in factory period': 'O fechamento pertence ao período histórico avaliado pelo Factory.',
  'factory mss history digest mismatch': 'O histórico do MSS diverge da cópia usada pelo Factory.',
  'factory mss history identity mismatch': 'O histórico do MSS não corresponde ao mercado, contrato ou período da campanha.',
  'factory mss history not yet available': 'O histórico do Factory ainda não estava disponível na hora da decisão.',
  'mss active listing changed': 'A listagem atual do contrato na fonte diverge da listagem aprovada.',
  'mss candle still open or unaligned': 'O candle de 15m estava aberto ou fora do intervalo esperado.',
  'invalid mss ohlcv': 'O histórico de 15m contém preços ou volume inválidos.',
  'incomplete contiguous mss last history': 'O histórico LAST de 15m tem candles ausentes ou fora de sequência.',
  'conflicting mss pulses': 'O indicador produziu pulsos MSS de compra e venda no mesmo candle.',
  'no ranked wick rejection': 'Nenhuma rejeição por pavio elegível na zona selecionada.',
  'no wick rejection': 'Não houve rejeição por pavio na zona selecionada.',
  'opposing wick rejections': 'Rejeições por pavio em direções opostas.',
  'last candle received after deadline': 'Candle recebido após o prazo da decisão.',
  'last candle unavailable by deadline': 'Candle indisponível até o prazo da decisão.',
  'decision deadline missed': 'Prazo da decisão esgotado.',
  'liquidity zones changed during the candle': 'As zonas de liquidez mudaram durante o candle.',
  'no eligible pivot-zone snapshot at the candle open':
    'Sem zona de pivô elegível na abertura do candle.',
  'unrecognized signal reason': 'Motivo não reconhecido.',
  'This wallet already has a position in the contract.': 'A carteira já tinha posição no contrato.',
  'This wallet already has a pending entry on the contract.': 'A carteira já tinha uma ordem de entrada aberta neste contrato.',
  'The paper wallet already recorded an order for this signal.': 'A carteira paper já registrou a ordem deste sinal.',
  'The Bybit bid/ask spread exceeded the paper campaign limit.': 'O spread no livro de execução excedeu o teto configurado na campanha paper.',
  'The simulated entry price does not define a valid sweep stop and target.': 'O preço da entrada simulada não permite formar o stop e o alvo solicitados.',
  'No exact BingX USDT-M listing.':
    'O catálogo consultado na decisão não continha um perpétuo USDT-M equivalente na BingX.',
  'Venue leverage unverified or above the account limit.':
    'O executor não confirmou uma alavancagem dentro do limite. Esse recibo não registrou os valores por lado.',
  'Venue leverage exceeds the authorized maximum.': 'A alavancagem da corretora excedeu o teto autorizado.',
  'Venue leverage could not be verified.': 'O executor não conseguiu confirmar a alavancagem na corretora.',
}

function explanation(message: string) {
  const exceeded = /^Leverage exceeds the authorized maximum for ([A-Z0-9-]+) (LONG|SHORT)\. Observed (\d+(?:\.\d+)?)x, maximum (\d+(?:\.\d+)?)x\.$/.exec(message)
  if (exceeded) {
    const [, contract, side, observed, maximum] = exceeded
    return `${contract} ${side} estava em ${observed}× na corretora. O teto autorizado era ${maximum}×.`
  }
  const unverified = /^Leverage unverified for ([A-Z0-9-]+) (LONG|SHORT)\. Authorized maximum (\d+(?:\.\d+)?)x\.$/.exec(message)
  if (unverified) {
    const [, contract, side, maximum] = unverified
    return `O executor não conseguiu confirmar a alavancagem de ${contract} ${side}. O teto autorizado era ${maximum}×.`
  }
  return translatedReasons[message] ?? message
}

function utc(stamp: number | null) {
  return stamp === null ? '—' : new Date(stamp).toISOString().replace('T', ' ').replace('Z', ' UTC')
}

export function ReceiptResult({ receipt }: { receipt: SideReceipt | null }) {
  return (
    <div className="sig-outcome" data-status={receipt?.outcome}>
      <b>{receipt ? (receipt.outcome ?? 'Sem resultado') : 'Sem recibo'}</b>
      {receipt?.reasons.length
        ? receipt.reasons.map((reason) => <span key={reason}>{explanation(reason)}</span>)
        : receipt?.outcome !== 'PASS' && receipt && <span>Motivo não informado</span>}
    </div>
  )
}

const smaFields: Record<string, string> = {
  short_sma_previous: 'SMA50 anterior', long_sma_previous: 'SMA100 anterior',
  short_sma: 'SMA50', long_sma: 'SMA100', rsi: 'RSI14 (Wilder)',
  rsi_ma: 'SMA200 do RSI', rsi_ma_previous: 'SMA200 do RSI anterior',
  rsi_ma_slope: 'Variação da SMA200 do RSI',
  atr: 'ATR14', reference_price: 'Fechamento do sinal', risk_distance: 'Distância de 1R',
  planned_initial_stop: 'Stop inicial', planned_take_profit: 'Alvo 3R',
  planned_breakeven_trigger: 'Gatilho de breakeven',
}
const indicatorValue = new Intl.NumberFormat('pt-BR', { maximumSignificantDigits: 12 })

function ReceiptDetail({ side, receipt }: { side: string; receipt: SideReceipt | null }) {
  return (
    <section className="sig-receipt" aria-label={'Recibo ' + side}>
      <h4>{side}</h4>
      <ReceiptResult receipt={receipt} />
      {receipt && (
        <dl>
          {receipt.indicators ? <>
            {Object.entries(smaFields).map(([key, name]) => receipt.indicators?.[key] != null && (
              <Fragment key={key}><dt>{name}</dt><dd>{indicatorValue.format(receipt.indicators[key])}</dd></Fragment>
            ))}
            {receipt.confirmedAt && <><dt>Fechamento UTC</dt><dd>{utc(receipt.confirmedAt)}</dd></>}
            {receipt.eventId && <><dt>Evento QuantInsight</dt><dd>{receipt.eventId}</dd></>}
            {receipt.exitPolicy && <><dt>Política de saída</dt><dd>{receipt.exitPolicy}</dd></>}
          </> : receipt.outcome !== 'DISABLED' && <><dt>Fonte da zona</dt><dd>{receipt.zoneSource ?? '—'}</dd></>}
          <dt>Avaliação</dt>
          <dd>{utc(receipt.evaluatedAt)}</dd>
          <dt>Validade</dt>
          <dd>{utc(receipt.validUntil)}</dd>
          <dt>Recibo</dt>
          <dd>{receipt.receiptId ?? '—'}</dd>
        </dl>
      )}
    </section>
  )
}

const destinationName = { paper: 'Paper', bybit: 'Bybit', bingx: 'BingX' }

function evaluationSummary(event: SignalEvent) {
  if (event.short?.outcome === 'DISABLED')
    return event.long?.outcome === 'UNAVAILABLE' ? 'Dados indisponíveis para compra' : 'Avaliado sem setup de compra'
  if (event.long?.outcome === 'UNAVAILABLE' && event.short?.outcome === 'UNAVAILABLE')
    return 'Long e Short indisponíveis'
  if (event.long?.outcome === 'FAIL' && event.short?.outcome === 'FAIL') return 'Sem sinal'
  return 'Sem lado selecionado'
}

function outcomeTitle(
  event: SignalEvent,
  outcome: ExecutionOutcome,
  destination: SignalDestination,
) {
  const account = destinationName[destination.venue]
  const titles = {
    unavailable: 'Evidência indisponível',
    no_record: 'Sem registro de execução',
    no_fill: 'Sem fill de abertura',
    not_sent: 'Ordem não enviada',
    declined: account + ' recusou',
    signals_only: 'Paper desativado nesta barra',
    unpublished: 'Publicação não localizada',
    observed: 'Simulação registrada',
    awaiting_quote: 'Aguardando cotação para enviar',
    awaiting_depth: 'Aguardando liquidez na BingX',
    pending: 'Ordem aguarda confirmação',
    cancelled: 'Ordem cancelada',
    partial: account + ' abriu parcialmente',
    opened: account + ' abriu posição',
  }
  const prefix =
    event.side === 'long' ? 'Long detectado → ' : event.side === 'short' ? 'Short detectado → ' : ''
  return prefix + titles[outcome.status]
}

function OutcomeResult({
  outcome,
  event,
  destination,
}: {
  outcome: ExecutionOutcome
  event: SignalEvent
  destination: SignalDestination
}) {
  const trace = outcome.reversal
  const filled = outcome.status === 'partial' || outcome.status === 'opened'
  const title = outcomeTitle(event, outcome, destination)
  const spread = destination.venue === 'bingx' ? formatSpreadBps(outcome.spreadBps) : null
  return (
    <li className="sig-execution-result" data-status={outcome.status}>
      {outcome.strategyId && <small>{outcome.strategyId}</small>}
      <strong>{title}</strong>
      {outcome.message && outcome.message !== title && <p>{explanation(outcome.message)}</p>}
      {outcome.depthNote && <p>{outcome.depthNote}</p>}
      <dl>
        {trace && <>
          <dt>Resultado</dt>
          <dd>{reversalSummary(trace.desired, trace.actual, trace.reason, trace.legs.find(l => l.leg === 'close')?.side)}</dd>
          <dt>Política</dt><dd>{trace.policy} · {trace.recovered ? 'recuperado' : 'observado'}</dd>
          <dt>Desejada / efetiva</dt><dd>{trace.desired.toUpperCase()} / {trace.actual.toUpperCase()} · {trace.residual}</dd>
          <dt>Recebido</dt><dd>{utc(trace.receivedAt)}</dd>
          <dt>Decisão</dt><dd>{utc(trace.decisionAt)}</dd>
          {trace.legs.map(leg => <Fragment key={leg.receiptId}>
            <dt>{leg.leg === 'close' ? 'Fechamento' : 'Abertura'}</dt>
            <dd>{utc(leg.at)} · {leg.side.toUpperCase()} · {leg.quantity} @ {leg.price}</dd>
            <dt>Nominal / taxa</dt><dd>{leg.nominal} / {leg.fee} USDT</dd>
            <dt>Recibo</dt><dd>{leg.receiptId}</dd>
            <dt>Ordem Paper</dt><dd>{leg.orderId}</dd>
          </Fragment>)}
        </>}
        {outcome.symbol && (
          <>
            <dt>Contrato</dt>
            <dd>{outcome.symbol}</dd>
          </>
        )}
        {outcome.orderStatus && (
          <>
            <dt>{outcome.chaseLegs ? 'Última ordem' : outcome.status === 'not_sent' ? 'Reserva local' : 'Ordem'}</dt>
            <dd>{outcome.status === 'not_sent' && outcome.orderStatus === 'rejected' ? 'Recusada' : outcome.orderStatus}</dd>
          </>
        )}
        {outcome.orderQuantity != null && (
          <>
            <dt>{outcome.chaseLegs ? 'Qtd. inicial' : outcome.status === 'observed' ? 'Qtd. estimada' : outcome.status === 'not_sent' ? 'Qtd. reservada' : 'Qtd. da ordem'}</dt>
            <dd>{outcome.orderQuantity}</dd>
          </>
        )}
        {spread !== null && (
          <>
            <dt>Spread na BingX</dt>
            <dd>{spread} bps</dd>
          </>
        )}
        {outcome.orderType && <><dt>Tipo de ordem</dt><dd>{outcome.orderType === 'Market' ? 'A mercado' : 'Limite'}</dd></>}
        {outcome.timeInForce && <><dt>Validade</dt><dd>{outcome.timeInForce}{outcome.chaseLegs ? ' · Chase passivo' : ''}</dd></>}
        {outcome.limitPrice && <><dt>{outcome.chaseLegs ? 'Último limite · USDT' : 'Preço limite · USDT'}</dt><dd>{outcome.limitPrice}</dd></>}
        {outcome.chaseLegs != null && <><dt>Tentativas de reposição</dt><dd>{outcome.chaseLegs - 1}</dd></>}
        {outcome.entryDeadlineMs != null && <><dt>Prazo do sinal</dt><dd>{utc(outcome.entryDeadlineMs)}</dd></>}
        {outcome.chaseReason && <><dt>Chase</dt><dd>{outcome.chaseReason}</dd></>}
        {outcome.lateFillMs != null && <><dt>Fill após o prazo</dt><dd>{utc(outcome.lateFillMs)}</dd></>}
        {outcome.quantity != null && (
          <>
            <dt>Qtd. executada</dt>
            <dd>{outcome.quantity}</dd>
          </>
        )}
        {outcome.at != null && (
          <>
            <dt>{filled ? 'Último fill' : 'Registro'}</dt>
            <dd>{utc(outcome.at)}</dd>
          </>
        )}
      </dl>
    </li>
  )
}

export function SignalDetailPanel({
  event,
  campaignId,
  destination,
  visible,
}: {
  event: SignalEvent
  campaignId: string | null
  destination: SignalDestination
  visible: boolean
}) {
  const { detail, loading, error } = useSignalDetail(visible, campaignId, event, destination)
  const route = stockRoute(event.stockRoute)
  return (
    <div className="sig-evidence" aria-label={'Detalhes de ' + event.symbol}>
      <StockRouteDetails route={route} />
      <section className="sig-execution" aria-label="Resultado da execução">
        <h4>
          Execução <span>{destination.label}</span>
        </h4>
        {event.side && error && detail && (
          <p className="sig-detail-error" role="status">
            {error} Exibindo a última consulta desta conta.
          </p>
        )}
        {!event.side ? (
          <p>{evaluationSummary(event)}</p>
        ) : !destination.id ? (
          <p>Selecione uma carteira ou conta para consultar a execução.</p>
        ) : error && !detail ? (
          <p className="sig-detail-error" role="status">
            {error}
          </p>
        ) : loading || !detail ? (
          <p role="status">Consultando a execução…</p>
        ) : detail.outcomes.length ? (
          <ul>
            {detail.outcomes.map((outcome, index) => (
              <OutcomeResult
                key={index}
                outcome={outcome}
                event={event}
                destination={destination}
              />
            ))}
          </ul>
        ) : (
          <p>Sem resultado disponível para este recibo.</p>
        )}
      </section>
      <section className="sig-entry-evidence" aria-label="Dados da entrada">
        <h4>Entrada</h4>
        <dl>
          <dt>Fechamento</dt>
          <dd>{utc(event.barEnd)}</dd>
          {event.detectedAt !== null && (
            <>
              <dt>Detecção</dt>
              <dd>{utc(event.detectedAt)}</dd>
            </>
          )}
          <dt>Regra</dt>
          <dd>{event.entryRule ?? '—'}</dd>
          <dt>Chave da entrada</dt>
          <dd>{event.entryKey}</dd>
          <dt>Recibo de entrada</dt>
          <dd>{event.entryReceiptId ?? '—'}</dd>
          {event.paperEntries === false && (
            <>
              <dt>Paper nesta barra</dt>
              <dd>Entradas desativadas</dd>
            </>
          )}
          {event.referencePrice && (
            <>
              <dt>Preço {route ? stockVenue[route.source] : 'da fonte'}</dt>
              <dd>{event.referencePrice} USDT</dd>
            </>
          )}
          <dt>Variantes elegíveis</dt>
          <dd>
            {event.strategies.length ? event.strategies.map((id) => <div key={id}>{id}</div>) : '—'}
          </dd>
        </dl>
      </section>
      <div className="sig-side-receipts">
        <ReceiptDetail side="Long" receipt={event.long} />
        <ReceiptDetail side="Short" receipt={event.short} />
      </div>
    </div>
  )
}
