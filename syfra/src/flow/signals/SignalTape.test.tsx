import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { SignalDetailPanel } from './SignalDetail'
import { SignalTapeView } from './SignalTape'
import { useSignalDetail } from './useSignalTape'
import { isSignalDetail } from './validate'
import { mssPreset } from '../../research/contract'
import type {
  ExecutionOutcome,
  SignalDestination,
  SignalTapeSnapshot,
  SignalListView,
  SignalEvent,
} from './types'

vi.mock('./useSignalTape', () => ({ useSignalDetail: vi.fn(), useSignalTape: vi.fn() }))

const venue: SignalDestination = { venue: 'bingx', id: 'desk-a', label: 'BingX · desk-a' }
const end = Date.UTC(2025, 0, 3, 19, 30)
const snapshot: SignalTapeSnapshot = {
  status: 'ready',
  campaignId: 'signals-test',
  heartbeatAt: '2025-01-03T19:30:03Z',
  nextCursor: 'next-page',
  events: [
    {
      id: 'row-hash',
      symbol: 'BTCUSDT',
      side: 'short',
      entryRule: 'wick_sweep',
      entryKey: 'rule-key',
      entryReceiptId: 'full-entry-receipt',
      barEnd: end,
      detectedAt: end + 8000,
      strategies: ['BTCUSDT:wick_sweep_t8', 'BTCUSDT:wick_sweep_t16'],
      referencePrice: '0.00000001305700',
      long: {
        outcome: 'FAIL',
        reasons: ['no ranked wick rejection'],
        zoneSource: 'pivot_proxy',
        receiptId: 'long-side-receipt',
        evaluatedAt: end + 7999,
        validUntil: end + 15000,
      },
      short: {
        outcome: 'PASS',
        reasons: [],
        zoneSource: 'pivot_proxy',
        receiptId: 'short-side-receipt',
        evaluatedAt: end + 8000,
        validUntil: end + 15000,
      },
    },
  ],
}
const event = snapshot.events[0]
function render(
  page: SignalTapeSnapshot | null,
  view: SignalListView = 'detected',
  error: string | null = null,
  destination = venue,
) {
  return renderToStaticMarkup(
    <SignalTapeView
      visible
      view={view}
      destination={destination}
      pageNumber={1}
      snapshot={page}
      error={error}
      loading={!page}
      onView={vi.fn()}
      onPage={vi.fn()}
    />,
  )
}
function detail(outcomes: ExecutionOutcome[], signal: SignalEvent = event, destination = venue) {
  vi.mocked(useSignalDetail).mockReturnValue({
    detail: {
      id: signal.id,
      campaignId: 'signals-test',
      entryReceiptId: signal.entryReceiptId,
      outcomes,
    },
    loading: false,
    error: null,
  })
  return renderToStaticMarkup(
    <SignalDetailPanel campaignId="signals-test" event={signal} destination={destination} visible />,
  )
}

describe('signal tape', () => {
  it('distinguishes a confirmed simulated close from a refused opposite entry', () => {
    const outcome: ExecutionOutcome = {
      status: 'declined', message: 'Paper · simulação',
      reversal: {
        policy: 'stop_and_reverse@1.1.0', desired: 'short', actual: 'flat', residual: '0',
        receivedAt: end + 500, decisionAt: end + 700, reason: 'spread_exceeds_limit', recovered: true,
        legs: [{ leg: 'close', side: 'long', quantity: '0.999', price: '99', nominal: '98.901',
          fee: '0.05439555', at: end + 850, receiptId: 'leg-proof:close', orderId: 'order-proof' }],
      },
    }
    const envelope = { id: event.id, campaignId: snapshot.campaignId, entryReceiptId: event.entryReceiptId }
    expect(isSignalDetail({ ...envelope, outcomes: [outcome] })).toBe(true)
    expect(isSignalDetail({ ...envelope, outcomes: [{ ...outcome, reversal: { ...outcome.reversal, legs: [{}] } }] })).toBe(false)
    const html = detail([outcome], event, { venue: 'paper', id: 'test', label: 'Paper' })
    expect(html).toContain('LONG encerrado. SHORT recusado por spread. Posição zerada.')
    for (const field of ['SHORT / FLAT', 'leg-proof:close', 'order-proof', '0.05439555', 'recuperado'])
      expect(html).toContain(field)
  })

  it('renders the SMA setup values, risk levels and disabled short side from the receipt', () => {
    const signal: SignalEvent = {
      ...event, side: 'long', entryRule: 'sma_crossover_long_rsima@1.0.0',
      long: {
        ...event.long!, outcome: 'PASS', reasons: [], zoneSource: null,
        confirmedAt: end - 1, eventId: 'quantinsight-setup-01',
        indicators: {
          short_sma: 115.2, long_sma: 115, rsi: 61, rsi_ma: 50,
          atr: 2, planned_initial_stop: 112.25, planned_take_profit: 128.25,
          planned_breakeven_trigger: 120.25,
        },
      },
      short: { ...event.short!, outcome: 'DISABLED', zoneSource: null, reasons: ['long only strategy'] },
    }
    const html = detail([], signal)
    for (const [term, value] of [
      ['SMA50', '115,2'], ['RSI14 (Wilder)', '61'], ['Stop inicial', '112,25'],
      ['Alvo 3R', '128,25'], ['Gatilho de breakeven', '120,25'], ['Evento QuantInsight', 'quantinsight-setup-01'],
    ]) expect(html).toContain(`<dt>${term}</dt><dd>${value}</dd>`)
    expect(html).toContain('Esta estratégia opera somente comprada.')
    expect(html).toContain('2025-01-03 19:29:59.999 UTC')
    expect(html).not.toContain('Fonte da zona')
  })

  it('shows the recorded order type alongside its time in force without guessing for old receipts', () => {
    const base = { status: 'pending', message: 'Entrada enviada.', timeInForce: 'IOC' } as const
    const market = detail([{ ...base, orderType: 'Market' }])
    expect(market).toContain('<dt>Tipo de ordem</dt><dd>A mercado</dd>')
    expect(market).toContain('<dt>Validade</dt><dd>IOC</dd>')
    expect(market).not.toContain('Preço limite')
    expect(detail([{ ...base, orderType: 'Limit', limitPrice: '101' }])).toContain('<dt>Tipo de ordem</dt><dd>Limite</dd>')
    expect(detail([base])).not.toContain('Tipo de ordem')
    const envelope = { id: event.id, campaignId: 'campaign', entryReceiptId: null }
    for (const outcome of [base, { ...base, orderType: 'Market' }, { ...base, orderType: 'Limit' }])
      expect(isSignalDetail({ ...envelope, outcomes: [outcome] })).toBe(true)
    expect(isSignalDetail({ ...envelope, outcomes: [{ ...base, orderType: 'GTC' }] })).toBe(false)
  })
  it('shows the entire passive entry and the last replacement on its original receipt', () => {
    const html = detail([{ status: 'partial', message: 'Fill parcial confirmado.', timeInForce: 'GTC',
      chaseLegs: 2, orderStatus: 'cancelled', limitPrice: '0.03412', orderQuantity: '976', quantity: '150',
      entryDeadlineMs: end + 30_001, lateFillMs: end + 30_131 }])
    expect(html).toContain('GTC · Chase passivo')
    expect(html).toContain('<dt>Qtd. inicial</dt><dd>976</dd>')
    expect(html).toContain('<dt>Último limite · USDT</dt><dd>0.03412</dd>')
    expect(html).toContain('<dt>Tentativas de reposição</dt><dd>1</dd>')
    expect(html).toContain('<dt>Qtd. executada</dt><dd>150</dd>')
    expect(html).toContain('Fill após o prazo')
  })
  it('shows the receipt time, direction and exact price in detected signals', () => {
    const html = render(snapshot)
    expect(html).toContain('19:30:08')
    expect(html).toContain('SHORT')
    expect(html).toContain('wick sweep t8')
    expect(html).toContain('wick_sweep_t16')
    expect(html).toContain('0.00000001305700')
    expect(html).toContain('Heartbeat do Monitor · 2025-01-03T19:30:03.000Z')
  })

  it('lists one evaluation at its candle close with separate outcomes and reasons', () => {
    const html = render(snapshot, 'evaluations')
    expect(html).toContain('Fech. UTC')
    expect(html).toContain('19:30:00')
    expect(html).toContain('wick_sweep')
    expect(html).toContain('>FAIL<')
    expect(html).toContain('Nenhuma rejeição por pavio elegível')
    expect(html).toContain('>PASS<')
    expect(html.match(/class="sig-event"/g)).toHaveLength(1)
  })

  it('explains an evaluated MSS close without a pulse in both the Paper list and receipt', () => {
    const paper: SignalDestination = { venue: 'paper', id: null, label: 'Paper' }
    const signal: SignalEvent = { ...event, side: null, entryRule: mssPreset, detectedAt: null,
      long: { ...event.long!, outcome: 'FAIL', reasons: ['no mss pulse'], zoneSource: null },
      short: { ...event.short!, outcome: 'FAIL', reasons: ['no mss pulse'], zoneSource: null } }
    for (const html of [render({ ...snapshot, events: [signal] }, 'evaluations', null, paper), detail([], signal, paper)]) {
      expect(html.match(/>FAIL</g)).toHaveLength(2)
      expect(html.match(/Candle avaliado sem pulso MSS para este lado\./g)).toHaveLength(2)
      expect(html).not.toContain('Motivo não reconhecido')
    }
  })

  it('distinguishes a confirmed MSS side from missing inputs and an unrecognized reason', () => {
    const detected: SignalEvent = { ...event, entryRule: mssPreset,
      long: { ...event.long!, outcome: 'FAIL', reasons: ['no mss pulse'] },
      short: { ...event.short!, outcome: 'PASS', reasons: ['bearish mss'] } }
    const confirmed = detail([], detected)
    expect(confirmed).toContain('Candle avaliado sem pulso MSS para este lado.')
    expect(confirmed).toContain('Pulso MSS de venda confirmado no fechamento.')
    for (const [reason, label] of [
      ['mss history unavailable by deadline', 'O histórico de 15m estava indisponível no prazo da decisão.'],
      ['mss indicator invalid', 'O indicador MSS não produziu uma leitura válida neste fechamento.'],
      ['unrecognized signal reason', 'Motivo não reconhecido.'],
    ]) {
      const unavailable: SignalEvent = { ...detected, side: null, detectedAt: null,
        long: { ...detected.long!, outcome: 'UNAVAILABLE', reasons: [reason] },
        short: { ...detected.short!, outcome: 'UNAVAILABLE', reasons: [reason] } }
      for (const html of [render({ ...snapshot, events: [unavailable] }, 'evaluations'), detail([], unavailable)]) {
        expect(html.match(/>UNAVAILABLE</g)).toHaveLength(2)
        expect(html).toContain(label)
        expect(html).not.toContain(reason)
      }
    }
  })

  it('distinguishes waiting for a campaign or history from a confirmed empty list and a failed read', () => {
    expect(render(null)).toContain('Lendo o registro')
    expect(render({ ...snapshot, campaignId: null, status: 'waiting', events: [] })).toContain(
      'Aguardando uma campanha',
    )
    expect(render({ ...snapshot, status: 'waiting', events: [] })).toContain(
      'Consultando o histórico',
    )
    expect(render({ ...snapshot, events: [] })).toContain('Nenhum sinal detectado')
    expect(render({ ...snapshot, events: [] }, 'evaluations')).toContain(
      'Nenhuma avaliação registrada',
    )
    const interrupted = render({ ...snapshot, status: 'unavailable' })
    expect(interrupted).toContain('Exibindo a última leitura')
    expect(interrupted).toContain('BTCUSDT')
  })

  it('shows actual receipt identities, both eligible variants, and the confirmed fill evidence', () => {
    const order = detail([{ status: 'pending', message: 'Aguardando confirmação' }])
    expect(order).toContain('Ordem aguarda confirmação')
    expect(order).not.toContain('Qtd. executada')
    const partial = detail([
      {
        status: 'partial',
        message: 'Fill parcial registrado.',
        strategyId: event.strategies[1],
        orderQuantity: '5.000',
        quantity: '0.074000',
        at: end + 10301,
        symbol: 'BTC-USDT',
      },
    ])
    for (const expected of [
      'BingX · desk-a',
      'Short detectado → BingX abriu parcialmente',
      '0.074000',
      '5.000',
      '2025-01-03 19:30:10.301 UTC',
      'pivot_proxy',
      'full-entry-receipt',
      'long-side-receipt',
      'short-side-receipt',
      'BTCUSDT:wick_sweep_t8',
      'BTCUSDT:wick_sweep_t16',
    ])
      expect(partial).toContain(expected)
    expect(partial).not.toContain('row-hash')
  })

  it('shows a catalog block as an unsent entry and attributes only a venue rejection to BingX', () => {
    const excluded = detail([{ status: 'not_sent', message: 'No exact BingX USDT-M listing.' }])
    expect(excluded).toContain('Short detectado → Ordem não enviada')
    expect(excluded).toContain('perpétuo USDT-M equivalente na BingX')
    expect(excluded).not.toContain('BingX recusou')
    const rejected = detail([{ status: 'declined', orderStatus: 'rejected', message: 'Ordem de entrada rejeitada.' }])
    expect(rejected).toContain('Short detectado → BingX recusou')
  })

  it('shows a live receipt waiting for a quote before an order exists', () => {
    const outcome: ExecutionOutcome = {
      status: 'awaiting_quote',
      message: 'Aguardando cotação atual da Bybit dentro do prazo do sinal.',
      strategyId: event.strategies[0],
      at: end + 9000,
    }
    expect(isSignalDetail({ id: event.id, campaignId: snapshot.campaignId,
      entryReceiptId: event.entryReceiptId, outcomes: [outcome] })).toBe(true)
    const html = detail([outcome])
    expect(html).toContain('Short detectado → Aguardando cotação para enviar')
    expect(html).toContain(outcome.message)
    expect(html).not.toMatch(/Ordem aguarda confirmação|Reserva local|Qtd\. executada/)
  })

  it('distinguishes a depth wait from a submitted or declined order', () => {
    const outcome: ExecutionOutcome = {
      status: 'awaiting_depth',
      message: 'Aguardando volume para a quantidade integral, sem reservar margem ou vaga.',
      depthNote: 'Última leitura insuficiente · 0.1 de 0.999 dentro do limite de 99.98 USDT',
      entryDeadlineMs: end + 120_001,
    }
    expect(isSignalDetail({ id: event.id, campaignId: snapshot.campaignId,
      entryReceiptId: event.entryReceiptId, outcomes: [outcome] })).toBe(true)
    const html = detail([outcome])
    expect(html).toContain('Short detectado → Aguardando liquidez na BingX')
    expect(html).toContain('0.1 de 0.999')
    expect(html).toContain('Prazo do sinal')
    expect(html).not.toMatch(/Ordem aguarda confirmação|Ordem não enviada|Qtd\. executada/)
  })

  it('shows the leverage observed for the selected side only when recorded in that receipt', () => {
    const receipt = (message: string) => detail([{ status: 'not_sent', message }])
    const blocked = receipt('Leverage exceeds the authorized maximum for ATOM-USDT SHORT. Observed 20x, maximum 1x.')
    expect(blocked).toContain('ATOM-USDT SHORT estava em 20× na corretora. O teto autorizado era 1×.')
    expect(blocked).toContain('Ordem não enviada')
    expect(receipt('Leverage unverified for ATOM-USDT LONG. Authorized maximum 1x.')).toContain(
      'não conseguiu confirmar a alavancagem de ATOM-USDT LONG',
    )
    expect(receipt('Venue leverage unverified or above the account limit.')).toContain(
      'Esse recibo não registrou os valores por lado',
    )
  })

  it('explains a decision without a selected side, including when no account is selected', () => {
    vi.mocked(useSignalDetail).mockReturnValue({ detail: null, loading: false, error: null })
    for (const [outcome, summary] of [
      ['FAIL', 'Sem sinal'],
      ['UNAVAILABLE', 'Long e Short indisponíveis'],
      [null, 'Sem lado selecionado'],
    ] as const) {
      const receipt = outcome && { ...event.long!, outcome }
      const html = renderToStaticMarkup(
        <SignalDetailPanel
          event={{ ...event, side: null, long: receipt, short: receipt, paperEntries: false }}
          campaignId="signals-test"
          destination={{ ...venue, id: null }}
          visible
        />,
      )
      expect(html).toContain(summary)
      expect(html).toContain('Entradas desativadas')
      expect(html).not.toContain('Selecione uma carteira')
    }
  })
})
