import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ResearchReceipt, ResearchProfileDetails } from './ResearchReceipt'
import { ResearchEditor } from './ResearchEditor'
import { ResearchLiveControls } from './ResearchLiveControls'
import type { ResearchSession, WorkerControls } from './useResearch'
import type { ExecutionFeed } from '../execution/useExecution'
import { mssPreset, omexStructurePreset } from './contract'
import type { OmexStudySummary, ResearchRequest, ResearchTarget } from './contract'
import { conflictingDestination, mssSimulationWallet, requestTarget, researchReceiptMessage } from './target'
import { occPaperExample } from './example'
import type { WorkerControl } from '../strategies/control/contract'
import {
  applyRecord,
  exceedsResearchLimit,
  isRecord,
  researchFinished,
  researchText,
  restoreTicket,
  type ResearchTicket,
} from './session'

const requestId = '9ae01259-d731-4c07-aa57-167e2eb9a371'
const text = '- PF > 1,2\n- Drawdown =< 20%\nUse três núcleos.'
const record: ResearchRequest = {
  requestId,
  text,
  status: 'clarification',
  message: 'Qual capital?',
  version: 2,
}
const saved: ResearchTicket = {
  submission: { requestId, text, expectedRevision: 7, answer: '2.500 USDT', version: 2 },
  record,
  unconfirmed: true,
}
it('restores the interpreter attached to the receipt and accepts older receipts', () => {
  const agent = { provider: 'claude', model: 'sonnet', mcpMode: 'custom' } as const
  const ticket = { ...saved, record: { ...record, agent } }
  expect(restoreTicket(JSON.stringify(ticket))).toEqual(ticket)
  expect(isRecord(record)).toBe(true)
  expect(isRecord({ ...record, agent: { ...agent, provider: 'unknown' } })).toBe(false)
  const session = { ticket, execution: {} } as unknown as ResearchSession
  const markup = renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null }))
  expect(markup).toContain('Claude Code · sonnet · MCP personalizado')
})
describe('console research request', () => {
  it('restores the live margin choice and shows it in the receipt for either live venue', () => {
    for (const venue of ['bybit', 'bingx'] as const) {
      const target = { venue, accountId: 'desk', environment: 'mainnet' } as const
      const ticket = { ...saved, record: { ...record, target, positionSizing: 'margin_per_slot' } } as const
      expect(restoreTicket(JSON.stringify(ticket))).toEqual(ticket)
      const session = { ticket, execution: {} } as unknown as ResearchSession
      const html = renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null }))
      expect(html).toContain('Margem por vaga × alavancagem do contrato')
      expect(isRecord({ ...ticket.record, positionSizing: 'unknown' })).toBe(false)
      expect(isRecord({ ...ticket.record, target: { venue: 'paper', accountId: null } })).toBe(false)
    }
  })
  it('keeps the BingX fixed margin and position cap from an answered clarification', () => {
    const target = { venue: 'bingx', accountId: 'desk', environment: 'mainnet' } as const
    const answered = { ...saved, submission: { ...saved.submission, answer: '20 USDT de margem por posição, no máximo cinco posições.' } }
    const item = { ...record, target, version: 3, status: 'accepted', positionSizing: 'margin_per_slot', marginPerSlotUsdt: '20',
      receipt: { requestId, revision: 8, campaignId: 'campaign' }, profile: {
        preset: 'zustmme.bybit.pivot_sweep.v5', intent: 'start_research_and_paper', venue: 'bybit_linear',
        symbolUniverse: 'listed_crypto_usdt_perpetuals', initialCapitalUsdt: 1000,
        minProfitFactorExclusive: 1.2, maxDrawdownPctInclusive: 20, factoryCpuCores: 3, maxPositions: 5,
      } } as const
    const pending = { ...item, destinationReference: { id: 'b'.repeat(32), sha256: 'a'.repeat(64) },
      destinationCoverage: 'LONG 2/2 · SHORT 2/2', destinationReplayGap: 'Replay BingX pendente · manifest.json ausente.' }
    const restored = restoreTicket(JSON.stringify(applyRecord(answered, pending, true)))
    expect(restored?.record?.destinationReplayGap).toBe(pending.destinationReplayGap)
    expect(isRecord({ ...pending, destinationReplayGap: {} })).toBe(false)
    const details = renderToStaticMarkup(createElement(ResearchProfileDetails, { record: pending }))
    expect(details).toContain('Bybit Linear · distância de ROI preservada')
    expect(details).toContain(pending.destinationReplayGap)
    const leverage = { mode: 'venue_snapshot', source: 'd'.repeat(64), snapshot: pending.destinationReference } as const
    const compounded = { ...pending, profile: { ...pending.profile, backtestSizing: 'available_equity',
      backtestLeverage: leverage } } as const
    expect(isRecord(compounded)).toBe(true)
    const html = renderToStaticMarkup(createElement(ResearchProfileDetails, { record: compounded }))
    expect(html).toContain('BingX congelada por contrato e lado')
    expect(html).not.toContain('a 1× por entrada')
    expect(isRecord({ ...compounded, profile: { ...compounded.profile, backtestLeverage:
      { mode: 'fixed_leverage', source: leverage.source, multiplier: 0 } } })).toBe(false)
    const ticket = applyRecord(answered, item, true)
    expect(ticket.submission.answer).toBe(answered.submission.answer)
    expect(ticket.unconfirmed).toBe(false)
    expect(restoreTicket(JSON.stringify(ticket))).toEqual(ticket)
    for (const value of ['0', '-20', '20,00', '2e1', '1000000000000000000', '0.0000000000001', 20])
      expect(isRecord({ ...item, marginPerSlotUsdt: value })).toBe(false)
    expect(isRecord({ ...item, positionSizing: undefined })).toBe(false)
    expect(isRecord({ ...item, target: { ...target, venue: 'bybit' } })).toBe(false)
    const session = { ticket, execution: {} } as unknown as ResearchSession
    const markup = renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null }))
    expect(markup).toContain('<dt>Margem por posição solicitada</dt><dd>20 USDT · até 5 posições simultâneas</dd>')
  })
  it('shows the explicit Bybit book spread in the receipt and restores old receipts without an override', () => {
    const target = { venue: 'bybit', accountId: 'desk', environment: 'mainnet' } as const
    const item = { ...record, target, bybitEntrySpreadCapBps: '20' }
    const ticket = { ...saved, record: item }
    expect(restoreTicket(JSON.stringify(ticket))).toEqual(ticket)
    const session = { ticket, execution: {} } as unknown as ResearchSession
    const markup = renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null }))
    expect(markup).toContain('<dt>Spread de entrada solicitado na Bybit</dt><dd>≤ 20 bps</dd>')
    expect(isRecord({ ...record, target })).toBe(true)
    expect(isRecord({ ...item, bybitEntrySpreadCapBps: '20000' })).toBe(false)
    expect(isRecord({ ...item, target: { ...target, venue: 'bingx' } })).toBe(false)
  })
  it('restores and displays the requested leverage independently of the backtest profile', () => {
    const target = { venue: 'bybit', accountId: 'desk', environment: 'mainnet' } as const
    for (const [exactLeverage, label] of [[true, 'exigida'], [false, 'máxima']] as const) {
      const item = { ...record, target, maxLeverage: '5', exactLeverage }
      const ticket = { ...saved, record: item }
      expect(restoreTicket(JSON.stringify(ticket))).toEqual(ticket)
      const session = { ticket, execution: {} } as unknown as ResearchSession
      const markup = renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null }))
      expect(markup).toContain(`<dt>Alavancagem ${label} por contrato</dt><dd>5×</dd>`)
    }
    expect(isRecord({ ...record, maxLeverage: null, exactLeverage: null })).toBe(true)
    expect(isRecord({ ...record, maxLeverage: null, exactLeverage: true })).toBe(false)
    expect(isRecord({ ...record, maxLeverage: '5', exactLeverage: 'true' })).toBe(false)
  })
  it('recognizes the complete command before interpreting the thesis or shell history', () => {
    expect(researchText('/pesquisa')).toBe('')
    expect(researchText('/Pesquisa ' + text)).toBe(text)
    expect(researchText('/pesquisa\r\n' + text)).toBe(text)
    expect(researchText('/pesquisador ' + text)).toBe(null)
    expect(researchText('open factory')).toBe(null)
  })
  it('applies the byte limits before sending multilingual text and follow-ups', () => {
    expect(exceedsResearchLimit('á'.repeat(6000), false)).toBe(false)
    expect(exceedsResearchLimit('á'.repeat(6001), false)).toBe(true)
    expect(exceedsResearchLimit('à'.repeat(2001), true)).toBe(true)
  })
  it('restores the same unanswered operation and ignores out-of-order polling', () => {
    expect(restoreTicket(JSON.stringify(saved))).toEqual(saved)
    expect(restoreTicket('{')).toBeNull()
    expect(
      restoreTicket(
        JSON.stringify({ ...saved, submission: { ...saved.submission, requestId: 'bad' } }),
      ),
    ).toBeNull()
    expect(applyRecord(saved, { ...record, version: 1 }, false)).toBe(saved)
    expect(applyRecord(saved, { ...record, text: 'other' }, false)).toBe(saved)
    expect(applyRecord(saved, record, false).unconfirmed).toBe(true)
    expect(
      applyRecord(saved, { ...record, version: 3, status: 'interpreting' }, false).unconfirmed,
    ).toBe(false)
  })
  it('needs a matching controller receipt to show accepted execution', () => {
    expect(isRecord({ ...record, status: 'accepted', message: 'Factory iniciado.' })).toBe(false)
    expect(
      isRecord({
        ...record,
        status: 'accepted',
        receipt: { requestId, revision: 8, campaignId: null },
      }),
    ).toBe(true)
  })
  it('retires an initial executor start warning only for a current authorization of the same request', () => {
    const warning = 'Perfil aceito. Executor live pendente. Atualize o executor. Retome em Actions.'
    const target = { venue: 'bingx', accountId: 'desk', environment: 'mainnet' } as const
    const campaignId = 'campaign-b'
    const accepted: ResearchRequest = { ...record, status: 'accepted', executorStart: 'blocked',
      target, message: warning, receipt: { revision: 42, requestId, campaignId } }
    const now = Date.now()
    const current = { id: target.accountId, venue: target.venue, environment: target.environment,
      connected: true, mode: 'live', campaignId, researchRequestId: requestId, error: null, lastReconciledMs: now }
    const feed = (changes = {}, heartbeat = now, liveError = null as string | null) => ({
      status: { live: { workerHeartbeatMs: heartbeat, accounts: [{ ...current, ...changes }] }, liveError },
    }) as ExecutionFeed
    expect(researchReceiptMessage(accepted, campaignId, feed())).toBeUndefined()
    expect(accepted.message).toBe(warning)
    const initialReport = 'Registro da inicialização · ' + warning
    for (const changes of [{ researchRequestId: 'earlier' }, { campaignId: 'earlier' }, { mode: 'observe' },
      { id: 'other' }, { environment: 'vst' }, { connected: false }]) {
      expect(researchReceiptMessage(accepted, campaignId, feed(changes))).toBe(initialReport)
    }
    expect(researchReceiptMessage(accepted, campaignId, feed({ lastReconciledMs: null })))
      .toContain('Aguardando conciliação')
    expect(researchReceiptMessage(accepted, campaignId, feed({ error: 'Stream desconectado' })))
      .toBe('Stream desconectado')
    expect(researchReceiptMessage(accepted, campaignId, feed({}, now - 46_000))).toBe(initialReport)
    expect(researchReceiptMessage(accepted, campaignId, feed({}, now, 'indisponível'))).toBe(initialReport)
    expect(researchReceiptMessage(accepted, 'outra campanha', feed())).toBe(initialReport)
    expect(researchReceiptMessage({ ...accepted, executorStart: undefined, message: 'Outro aviso' },
      campaignId, feed())).toBe('Outro aviso')
  })
  it('opens live review from Actions after the worker publishes the exact 5× policy for this request', () => {
    const target = { venue: 'bybit', accountId: 'desk', environment: 'mainnet' } as const
    const campaignId = 'bybit-factory-5'
    const accepted: ResearchRequest = { ...record, status: 'accepted', executorStart: 'blocked',
      message: 'Atualize o executor para aplicar a alavancagem da pesquisa.', target,
      maxLeverage: '5', exactLeverage: true, receipt: { revision: 59, requestId, campaignId } }
    const now = Date.now()
    const proposal = { source: 'algomaker', policyRef: 'c'.repeat(64), researchRequestId: requestId,
      campaignId, balanceCap: 'availableAtAuthorization', policy: { universe: 'campaign', maxLeverage: '5', exactLeverage: true } }
    const account = { id: 'desk', venue: 'bybit', environment: 'mainnet', connected: true, mode: 'observe',
      allocation: { manualUsdt: '10', monitorUsdt: '50' }, campaignPolicy: proposal }
    const execution = (overrides = {}, heartbeat = now) => ({
      status: { live: { accounts: [{ ...account, ...overrides }], workerHeartbeatMs: heartbeat } },
    }) as unknown as ExecutionFeed
    const markup = (feed: ExecutionFeed) => renderToStaticMarkup(createElement(ResearchReceipt, {
      session: { ticket: { ...saved, record: accepted }, execution: feed } as unknown as ResearchSession,
      workers: { status: { campaignId, factory: { state: 'running' } } } as WorkerControls, paper: null,
    }))
    expect(researchReceiptMessage(accepted, campaignId, execution())).toContain('Aguardando sua autorização')
    expect(markup(execution())).toContain('Autorizar live na Bybit')
    const workerError = 'Atualize o executor para aplicar a alavancagem da pesquisa.'
    const before = execution({ campaignPolicy: null, campaignPolicyError: workerError })
    expect(researchReceiptMessage(accepted, campaignId, before)).toBe(workerError)
    for (const feed of [before, execution({ id: 'another-account' }), execution({ environment: 'testnet' }),
      execution({ campaignPolicy: { ...proposal, campaignId: 'other' } }),
      execution({ campaignPolicy: { ...proposal, researchRequestId: 'superseded' } }), execution({}, now - 121_000)]) {
      expect(markup(feed)).not.toContain('Autorizar live na Bybit')
      expect(researchReceiptMessage(accepted, campaignId, feed)).not.toContain('Aguardando sua autorização')
    }
  })
  it('shows the confirmed BingX entry choices while the controller status catches up', () => {
    const target = { venue: 'bingx', accountId: 'desk', environment: 'mainnet' } as const
    const campaignId = 'bingx-confirmed'
    const accepted: ResearchRequest = { ...record, status: 'accepted', target,
      receipt: { revision: 59, requestId, campaignId } }
    const proposal = {
      source: 'algomaker', balanceCap: 'availableAtAuthorization', policyRef: 'a'.repeat(64),
      marketEntryRef: 'b'.repeat(64), researchRequestId: requestId, campaignId,
      policy: { universe: 'intersection', maxLeverage: '10', positionSizing: 'margin_per_slot',
        marginPerSlotUsdt: '20', budgetUsdt: '100', orderCapUsdt: '20', maxPositions: 5 },
    }
    const account = { id: target.accountId, venue: target.venue, environment: target.environment,
      connected: true, mode: 'observe', allocation: { manualUsdt: '0', monitorUsdt: '100' } }
    const now = Date.now()
    function render(offers: Record<string, unknown>, activeCampaignId: string, item = accepted) {
      const execution = { status: { live: {
        accounts: [{ ...account, ...offers }], workerHeartbeatMs: now,
        catalogs: { mainnet: { status: 'ready', expiresAtMs: now + 60_000, symbols: ['BTCUSDT'] } },
      } } }
      return renderToStaticMarkup(createElement(ResearchLiveControls, {
        session: { ticket: { ...saved, record: item }, execution, activeCampaignId } as unknown as ResearchSession,
        target, composing: false, onSettings: () => {},
      }))
    }
    const pending = { ...accepted, destinationReplayGap: 'Replay BingX pendente · manifest.json ausente.' }
    const warning = render({ campaignPolicy: proposal }, campaignId, pending)
    expect(warning).toContain('Mineração na Bybit')
    expect(warning).toContain(pending.destinationReplayGap)
    expect(warning).not.toContain('Iniciar live na BingX')
    expect(researchReceiptMessage(pending, campaignId, {} as ExecutionFeed)).toContain('Sem autorização Live')
    const preview = render({ campaignPolicyPreview: proposal }, 'earlier')
    const published = render({ campaignPolicy: proposal }, 'earlier')
    for (const html of [preview, published]) {
      expect(html).toContain('Modo de entrada do Monitor')
      expect(html).toContain('A mercado')
      expect(html).toMatch(/<button[^>]* disabled="">Iniciar live na BingX<\/button>/)
    }
    expect(render({ campaignPolicyPreview: { ...proposal, researchRequestId: 'earlier' } }, 'earlier'))
      .not.toContain('Modo de entrada do Monitor')
    expect(render({ campaignPolicy: proposal }, campaignId))
      .toMatch(/<button class="st-action st-action-accent">Iniciar live na BingX<\/button>/)
  })
  it('reads persisted AlgoMaker receipts and rejects unknown engines and signal sources', () => {
    const model = {
      engine: 'AlgoMaker',
      version: '0.1.0',
      signals: 'QuantInsight',
      ruleHash: 'a'.repeat(64),
      modelsHash: 'b'.repeat(64),
    }
    const receipt = { requestId, revision: 8, campaignId: 'factory-campaign' }
    const request = { ...record, status: 'accepted' }
    expect(isRecord({ ...request, receipt: { ...receipt, model } })).toBe(true)
    for (const change of [{ signals: 'other' }, { engine: null }, { ruleHash: null }]) {
      expect(
        isRecord({ ...request, receipt: { ...receipt, model: { ...model, ...change } } }),
      ).toBe(false)
    }
  })
  it('restores both earlier profiles and the versioned live default without reinterpreting a receipt', () => {
    const profile = {
      preset: 'zustmme.bybit.pivot_sweep.v5', intent: 'start_research_and_paper',
      venue: 'bybit_linear', symbolUniverse: 'listed_crypto_usdt_perpetuals',
      initialCapitalUsdt: 1000, minProfitFactorExclusive: 1.2,
      maxDrawdownPctInclusive: 20, factoryCpuCores: 3,
    }
    expect(isRecord({ ...record, profile })).toBe(true)
    expect(isRecord({ ...record, profile: { ...profile, livePolicyVersion: 2 } })).toBe(true)
    expect(isRecord({ ...record, profile: { ...profile, livePolicyVersion: '2' } })).toBe(false)
    const paper = { ...profile, exitMode: 'sweep_wick_3r', riskRewardMultiple: 20,
      paperExecution: { entryMode: 'chase_once', exitMode: 'chase_continuous', leverage: 10, maxSpreadBps: 15 } }
    const target = { venue: 'paper', accountId: '00-paper-wallet' }
    expect(isRecord({ ...record, target, profile: paper })).toBe(true)
    const twoHour = { ...record, target, profile: { ...paper, timeframe: '2h' }, explicitFields: ['timeframe'] }
    expect(isRecord(twoHour)).toBe(true)
    expect(isRecord({ ...twoHour, profile: { ...paper, timeframe: '2m' } })).toBe(false)
    const session = { ticket: { ...saved, record: twoHour }, execution: {} } as unknown as ResearchSession
    expect(renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null })))
      .toContain('2h · LAST')
    for (const stopMode of ['market', 'limit_gtc', 'chase_once', 'chase_continuous']) {
      expect(isRecord({ ...record, target, profile: { ...paper, paperExecution: { ...paper.paperExecution, stopMode } } })).toBe(true)
    }
    expect(isRecord({ ...record, target, profile: { ...paper, paperExecution: { ...paper.paperExecution, stopMode: 'other' } } })).toBe(false)
    expect(isRecord({ ...record, target, profile: { ...paper, riskRewardMultiple: -1 } })).toBe(false)
    expect(isRecord({ ...record, target: { venue: 'bybit', accountId: 'primary' }, profile: paper })).toBe(false)
  })
  it('offers the independent MSS example for Paper and BingX', () => {
    const noop = () => {}
    for (const venue of ['paper', 'bingx', 'bybit'] as const) {
      const session = { editor: 'new', selectedTarget: { venue, accountId: 'desk' }, draft: '', execution: {} } as unknown as ResearchSession
      const markup = renderToStaticMarkup(createElement(ResearchEditor, { session,
        onClose: noop, onMinimize: noop, onSubmit: noop, onSettings: noop }))
      expect(markup.includes('<option value="mss">Market Structure Shift Independente · 15m</option>')).toBe(venue !== 'bybit')
      expect(markup.includes('<option value="occ">OCC EMA V1 · 15m · Stop and Reverse</option>')).toBe(venue === 'paper')
      expect(markup.includes('<option value="native">Catálogo AlgoMaker · Supertrend</option>')).toBe(venue === 'paper')
    }
  })
  it('keeps Sweep stops and timed exit controls out of an OCC draft', () => {
    const noop = () => {}
    const session = { editor: 'new', selectedTarget: { venue: 'paper', accountId: 'test-wallet' },
      draft: occPaperExample('test-wallet'), execution: {} } as unknown as ResearchSession
    const html = renderToStaticMarkup(createElement(ResearchEditor, {
      session, onClose: noop, onMinimize: noop, onSubmit: noop, onSettings: noop }))
    expect(html).toContain('QI_OCC_EMA')
    expect(html).not.toContain('Ordens e alvo do Paper')
  })
  it('shows both destinations after a clarification without offering a retry into the wrong account', () => {
    const noop = () => {}
    const selectedTarget = { venue: 'paper', accountId: 'test-wallet' } as const
    const target = { venue: 'bingx', environment: 'mainnet', accountId: 'test-desk' } as const
    const conflict = { ...record, status: 'blocked', selectedTarget, target } as const
    const ticket = restoreTicket(JSON.stringify({ ...saved, record: conflict, unconfirmed: false }))!
    const execution = {} as ExecutionFeed
    const receiptMessage = researchReceiptMessage(ticket.record, null, execution)
    const session = { ticket, execution, receiptMessage, selectedTarget, draft: '', editor: 'request' } as ResearchSession
    const editor = renderToStaticMarkup(createElement(ResearchEditor, {
      session, onClose: noop, onMinimize: noop, onSubmit: noop, onSettings: noop }))
    const receipt = renderToStaticMarkup(createElement(ResearchReceipt, {
      session, workers: {} as WorkerControls, paper: null }))
    for (const html of [editor, receipt]) {
      expect(html).toContain('Seleção original')
      expect(html).toContain('Paper · test-wallet')
      expect(html).toContain('Live · BingX · test-desk · mainnet')
      expect(html).toContain('Nova pesquisa')
      expect(html).not.toMatch(/Retomar pedido|Execução live da pesquisa/)
    }
    expect(conflictingDestination({ ...conflict, target: selectedTarget })).toBeNull()
    expect(conflictingDestination({ ...conflict, target: { ...selectedTarget, accountId: 'other' } })).toBeNull()
    expect(conflictingDestination({ ...conflict, target: { ...target, environment: null } })).toBeNull()
    expect(conflictingDestination({ ...conflict, status: 'accepted' })).toBeNull()
    expect(conflictingDestination({ ...conflict, selectedTarget: { ...target, environment: 'vst' } })).toEqual(target)
  })
  it('keeps compounded Sweep sizing separate from the selected BingX margin and ceiling', () => {
    for (const preset of ['zustmme.bybit.pivot_sweep.v5', 'zustmme.bybit.pivot_sweep.v6']) {
      const profile = {
        preset, intent: 'start_research_and_paper', venue: 'bybit_linear', timeframe: '15m',
        symbolUniverse: 'listed_crypto_usdt_perpetuals', backtestSizing: 'available_equity',
        initialCapitalUsdt: 100, minProfitFactorExclusive: 1.2, maxDrawdownPctInclusive: 4.25, drawdownComparison: 'lt',
        oosDays: 43, entryWindowSeconds: 45, maxPositions: 5, factoryCpuCores: 2, livePolicyVersion: 2,
        ...(preset.endsWith('v6') ? { sweepExits: 'timed' } : {}),
      }
      const target = { venue: 'bingx', accountId: 'desk', environment: 'mainnet' }
      const accepted = { ...record, status: 'accepted', profile, target, receipt: { requestId, revision: 8, campaignId: 'sweep' },
        positionSizing: 'margin_per_slot', useVenueLeverage: true, maxLeverage: '7' }
      const ticket = { ...saved, record: accepted }
      expect(restoreTicket(JSON.stringify(ticket))).toEqual(ticket)
      expect(isRecord({ ...accepted, positionSizing: undefined })).toBe(false)
      expect(isRecord({ ...accepted, exactLeverage: true })).toBe(false)
      expect(isRecord({ ...accepted, profile: { ...profile, fixedQuoteUsdt: 250 } })).toBe(false)
      const session = { ticket, execution: {} } as unknown as ResearchSession
      const markup = renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null }))
      expect(markup).toContain('100% do patrimônio disponível')
      expect(markup).toContain('Vigente na BingX por lado e contrato')
      expect(markup).not.toContain('250 USDT')
    }
  })
  it('restores an MSS receipt with compounded backtest and separate BingX terms', () => {
    const profile = {
      preset: mssPreset, intent: 'start_research_and_paper', venue: 'bybit_linear', timeframe: '15m',
      symbolUniverse: 'listed_crypto_usdt_perpetuals', backtestSizing: 'available_equity',
      initialCapitalUsdt: 100, minProfitFactorExclusive: 1.2, maxDrawdownPctInclusive: 2.75, drawdownComparison: 'lt',
      oosDays: 45, entryWindowSeconds: 120, maxPositions: 5, factoryCpuCores: 2,
      strategyParameters: { mss_profile: 'Balanced', mss_confirm_with: 'Close', require_break_quality: true,
        mss_atr_length: 14, event_confirmation: 'Bar Close' },
    } as const
    const target = { venue: 'bingx', accountId: 'desk', environment: 'mainnet' } as const
    const accepted = { ...record, status: 'accepted', profile, target, receipt: { requestId, revision: 8, campaignId: 'mss-campaign' },
      positionSizing: 'margin_per_slot', bingxEntrySpreadCapBps: '15', useVenueLeverage: true } as const
    const ticket = { ...saved, record: accepted }
    expect(restoreTicket(JSON.stringify(ticket))).toEqual(ticket)
    expect(researchFinished(accepted)).toBe(true)
    expect(isRecord({ ...accepted, maxLeverage: '5' })).toBe(false)
    for (const changed of [{ backtestSizing: undefined }, { fixedQuoteUsdt: 100 }, { timeframe: '2h' },
      { maxPositions: 4 }, { entryWindowSeconds: 30 }, { initialCapitalUsdt: 1000 },
      { strategyParameters: { ...profile.strategyParameters, mss_confirm_with: 'Wick' } }]) {
      expect(isRecord({ ...accepted, profile: { ...profile, ...changed } })).toBe(false)
    }
    const session = { ticket, execution: {} } as unknown as ResearchSession
    const markup = renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null }))
    for (const value of ['Market Structure Shift Independente · QuantInsight 1.0.0', '100 USDT', '100% do patrimônio disponível',
      '45 dias UTC completos', '&lt; 2.75%', '1/5 da margem dedicada ao Monitor', 'Vigente na BingX por lado e contrato',
      '≤ 15 bps no livro da BingX', '120 s após o fechamento']) expect(markup).toContain(value)
    expect(markup).not.toMatch(/Nominal por entrada|Liquidity Sweep|Pivôs de preço/)
    const paper = { ...accepted, target: { venue: 'paper', accountId: 'paper-wallet' }, positionSizing: undefined,
      bingxEntrySpreadCapBps: undefined, useVenueLeverage: undefined } as const
    expect(isRecord(paper)).toBe(true)
    expect(isRecord({ ...paper, target: { venue: 'bybit', accountId: 'primary' } })).toBe(false)
    const editor = { ...session, editor: 'request', ticket: { ...ticket, record: paper } } as unknown as ResearchSession
    const paperMarkup = renderToStaticMarkup(createElement(ResearchReceipt, { session: editor, workers: {} as WorkerControls, paper: null }))
    expect(paperMarkup).toContain('Paper · backtest e sinais de referência')
    expect(paperMarkup).not.toMatch(/Parâmetros do Monitor BingX|Carteira paper/)
    const noop = () => {}
    const editorMarkup = renderToStaticMarkup(createElement(ResearchEditor, { session: editor,
      onClose: noop, onMinimize: noop, onSubmit: noop, onSettings: noop }))
    expect(editorMarkup).toContain('100% do patrimônio disponível')
    expect(editorMarkup).not.toContain('Parâmetros do Monitor BingX')

    const simulation = { ...paper, receipt: { ...paper.receipt, paperWalletId: 'paper-wallet' } }
    expect(isRecord(simulation)).toBe(true)
    expect(isRecord({ ...accepted, receipt: simulation.receipt })).toBe(false)
    expect(isRecord({ ...simulation, receipt: { ...simulation.receipt, paperWalletId: 'wrong-wallet' } })).toBe(false)
    expect(mssSimulationWallet(paper)).toBeUndefined()
    expect(mssSimulationWallet(simulation)).toBe('paper-wallet')
    const control: WorkerControl = { available: true, campaignId: paper.receipt.campaignId,
      mssPaperExecution: true, paperEntries: true, paperWalletId: 'paper-wallet',
      intent: 'start', revision: 9, lastCommand: null, factory: { state: 'completed' },
      executor: { state: 'running' }, admission: { state: 'accepting' } }
    expect(mssSimulationWallet(paper, { ...control, campaignId: 'another' })).toBeUndefined()
    expect(mssSimulationWallet(paper, { ...control, mssPaperExecution: undefined })).toBeUndefined()
    expect(mssSimulationWallet(simulation, { ...control, mssPaperExecution: false })).toBeUndefined()
    expect(mssSimulationWallet(paper, control)).toBe('paper-wallet')
    const workers = { status: control } as WorkerControls
    const activePaper = renderToStaticMarkup(createElement(ResearchReceipt, { session: editor, workers, paper: null }))
    expect(activePaper).toContain('Paper · ordens simuladas')
    expect(activePaper).toContain('paper-wallet · capital inicial')
    expect(activePaper).toContain('Até cinco posições a 1×')
    expect(activePaper).toContain('100 USDT')
    const activeEditor = renderToStaticMarkup(createElement(ResearchEditor, {
      session: { ...editor, mssPaperWalletId: 'paper-wallet' }, onClose: noop, onMinimize: noop,
      onSubmit: noop, onSettings: noop,
    }))
    expect(activeEditor).toContain('Paper · ordens simuladas · paper-wallet')
  })
  it('renders the OMEX experiment as historical research and preserves its fixed study parameters', () => {
    const profile = {
      preset: omexStructurePreset, intent: 'start_research', venue: 'bybit_linear', timeframe: '15m',
      symbolUniverse: 'listed_crypto_usdt_perpetuals', entryWindowSeconds: 120, oosDays: 30, trainingDays: 30,
    } as const
    const omexStudy: OmexStudySummary = {
      trainingStart: '2026-10-12T00:00:00Z', oosStart: '2026-11-11T00:00:00Z', oosEnd: '2026-12-11T00:00:00Z',
      spreadLimitBps: 15, variants: 16, referenceVariants: 6, symbols: 2, cohortStatus: 'insufficient',
      marketHistoryPerspective: 'reconciled', positionFlowPerspective: 'reconciled',
      cutoffSpreadCoverage: { observed: 8, unverified: 0 },
      coverage: [{ symbol: 'BTCUSDT', eligible: 0, spreadUnverified: 8 }],
    }
    const selectedUniverse = 'selected_crypto_usdt_perpetuals'
    const item = { ...record, status: 'accepted', profile, target: { venue: 'paper', accountId: null },
      receipt: { requestId, revision: 8, campaignId: null, omexStudy } } as const
    expect(isRecord(item)).toBe(true)
    expect(isRecord({ ...item, receipt: { ...item.receipt, omexStudy: { ...omexStudy, marketHistoryPerspective: undefined } } })).toBe(true)
    expect(researchFinished(item)).toBe(true)
    expect(researchFinished({ ...item, status: 'interpreted', receipt: undefined })).toBe(false)
    expect(isRecord({ ...item, profile: { ...profile, symbolUniverse: selectedUniverse, symbols: ['BTCUSDT'] } })).toBe(true)
    expect(isRecord({ ...item, target: { venue: 'bybit', accountId: 'primary' } })).toBe(false)
    for (const options of [{ intent: 'start_research_and_paper' }, { timeframe: '2h' }, { entryWindowSeconds: 30 }, { factoryCpuCores: 3 },
      { oosDays: 3 }, { symbolUniverse: selectedUniverse, symbols: ['BTCUSDT', 'BTCUSDT'] }]) {
      expect(isRecord({ ...item, profile: { ...profile, ...options } })).toBe(false)
    }
    for (const report of [{ spreadLimitBps: 25 }, { oosStart: omexStudy.oosEnd }, { cohortStatus: 'unknown' },
      { referenceVariants: -1 }, { referenceVariants: 1.5 }, { positionFlowPerspective: 'unknown' },
      { marketHistoryPerspective: 'unavailable' },
      { cutoffSpreadCoverage: { observed: -1, unverified: 0 } },
      { coverage: [{ symbol: 'BTCUSDT', eligible: 12, spreadUnverified: -1 }] }]) {
      expect(isRecord({ ...item, receipt: { ...item.receipt, omexStudy: { ...omexStudy, ...report } } })).toBe(false)
    }
    const session = { ticket: { ...saved, record: item }, execution: {} } as unknown as ResearchSession
    const html = renderToStaticMarkup(createElement(ResearchReceipt, { session, workers: {} as WorkerControls, paper: null }))
    expect(html).toContain('Estudo histórico')
    expect(html).toContain('Estudo concluído')
    expect(html).toContain('Contratos do histórico OMEX')
    expect(html).toContain('<dt>Variantes com retorno de referência</dt><dd>6</dd>')
    expect(html).toContain('<dt>Velas e funding</dt><dd>Histórico REST reconciliado · disponibilidade na época da decisão sem comprovação</dd>')
    expect(html).toContain('Histórico reconciliado · disponibilidade na época da decisão sem comprovação')
    expect(html).toContain('<dt>Spread no corte</dt><dd>Referência OOS · 8 com bid/ask · 0 sem bid/ask</dd>')
    expect(html).toContain('A comparação de execução requer cotações bid/ask observadas da Bybit após a autorização, na janela de admissão.')
    expect(html).toContain('120 s a partir do fechamento que autoriza a entrada')
    expect(html).toContain('Até 15 bps pelo BBO observado da Bybit')
    expect(html).toContain('Spread não validado na admissão')
    expect(html).toContain('Cobertura por contrato · 1/2')
    expect(html).toContain('2026-10-12 até 2026-11-11 UTC, fim exclusivo')
    expect(html).toContain('BTCUSDT</th><td>0</td><td>8</td>')
    expect(html).toContain(`/api/strategies/research/${requestId}/report`)
    expect(html).not.toMatch(/Carteira paper|Simulado · dois ticks|Pivôs de preço/)

    const message = 'BTCUSDT · Clusters OMEX · 12/62 janelas consultadas.'
    const processing = { ...item, status: 'interpreted', receipt: undefined, message } as const
    expect(isRecord(processing)).toBe(true)
    const running = renderToStaticMarkup(createElement(ResearchReceipt, {
      session: { ...session, ticket: { ...saved, record: processing }, receiptMessage: message,
        error: 'A consulta ao pedido excedeu o tempo de espera. Tentando novamente.' },
      workers: {} as WorkerControls, paper: null,
    }))
    expect(running).toContain('Processando estudo histórico OMEX')
    expect(running).toContain(message)
    expect(running).toContain('A consulta ao pedido excedeu o tempo de espera. Tentando novamente.')
  })
  it('preserves the original selection during clarification and uses the resolved target after approval', () => {
    const selected: ResearchTarget = {
      venue: 'bybit',
      accountId: 'primary',
      environment: 'testnet',
    }
    const resolved: ResearchTarget = { venue: 'bingx', accountId: 'secondary', environment: 'vst' }
    const initial = { ...saved, submission: { ...saved.submission, target: selected } }
    const resumed = restoreTicket(JSON.stringify(initial))!
    expect(requestTarget(null)).toBeNull()
    expect(requestTarget(resumed.record, resumed.submission.target)).toEqual(selected)
    const accepted = {
      ...record,
      status: 'accepted' as const,
      version: 3,
      receipt: { requestId, campaignId: 'campaign', revision: 9 },
    }
    const receipt = applyRecord(
      resumed,
      { ...accepted, selectedTarget: selected, target: resolved },
      true,
    )
    expect(requestTarget(receipt.record, receipt.submission.target)).toEqual(resolved)
    expect(requestTarget(accepted, selected)).toEqual({ venue: 'paper', accountId: null })
  })
  it('rejects an environment that belongs to another venue on persisted or published research', () => {
    const invalid = { venue: 'bingx', accountId: 'desk', environment: 'testnet' }
    expect(isRecord({ ...record, target: invalid })).toBe(false)
    expect(
      restoreTicket(
        JSON.stringify({
          ...saved,
          unconfirmed: false,
          submission: { ...saved.submission, target: invalid },
        }),
      ),
    ).toBeNull()
  })
})

it('restores only the Paper OCC V1 contract and shows the reversal policy before dispatch', () => {
  const profile = {
    preset: 'open_close_cross_ema_15m@1.0.0', intent: 'start_research_and_paper', venue: 'bybit_linear',
    symbolUniverse: 'listed_crypto_usdt_perpetuals', initialCapitalUsdt: 100, timeframe: '15m',
    minProfitFactorExclusive: 1.2, maxDrawdownPctInclusive: 10, drawdownComparison: 'lt',
    factoryCpuCores: 4, maxPositions: 1, strategyParameters: { ema_period: 726 }, oosDays: 90,
    exitMode: 'stop_and_reverse', feeBps: 5.5, slippageBps: 2, backtestSizing: 'available_equity',
    paperExecution: { entryMode: 'market', exitMode: 'market', positionSizing: 'margin_per_slot', leverage: 1 },
  } as const
  const preview = { ...record, target: { venue: 'paper', accountId: 'wallet-1' }, profile } as const
  expect(isRecord(preview)).toBe(true)
  for (const n of [0, true, 2001, [], [726, 726]]) {
    expect(isRecord({ ...preview, profile: { ...profile, strategyParameters: { ema_period: n } } })).toBe(false)
  }
  expect(isRecord({ ...preview, target: { venue: 'bybit', accountId: 'x', environment: 'mainnet' } })).toBe(false)
  const html = renderToStaticMarkup(createElement(ResearchProfileDetails, { record: preview }))
  expect(html).toContain('QI_OCC_EMA')
  expect(html).toContain('3.630 candles')
  const composed = { ...preview, profile: { ...profile, preset: 'algomaker.native@1.0.0',
    exitMode: 'signal_exit', strategyParameters: {}, mining: { mode: 'backtest', seed: 127, folds: 3 },
    nativeStrategy: { indicators: [{ id: 'trend', code: 'SUPERTREND' }],
      entry_long: { kind: 'crossover' }, exit_long: { kind: 'crossunder' } } } }
  expect(isRecord(composed)).toBe(true)
  if (isRecord(composed)) {
    const panel = renderToStaticMarkup(createElement(ResearchProfileDetails, { record: composed }))
    expect(panel).toContain('Saída por sinal')
    expect(panel).toContain('SUPERTREND')
    expect(panel).not.toMatch(/Liquidity Sweep|Pivôs|8 e 16|Ordem no stop/)
  }
  expect(isRecord({ ...composed, profile: { ...composed.profile, nativeStrategy: undefined } })).toBe(false)
  const other: unknown = { ...preview, profile: { ...profile, preset: 'two_hour_pulses@1.0.0',
    timeframe: '2h', strategyParameters: { level: 7 } } }
  expect(isRecord(other)).toBe(true)
  if (isRecord(other)) {
    const generic = renderToStaticMarkup(createElement(ResearchProfileDetails, { record: other }))
    expect(generic).toContain('two_hour_pulses@1.0.0')
    expect(generic).toContain('Stop and Reverse')
    expect(generic).not.toMatch(/QI_OCC_EMA|Pivôs|8 e 16/)
  }
  expect(html).toContain('Stop and Reverse')
  expect(html).not.toMatch(/Pivôs|8 e 16|Ordem no stop|dois ticks/)
})
