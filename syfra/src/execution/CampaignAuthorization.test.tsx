import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { CampaignAuthorization } from './CampaignAuthorization'
import { campaignEntryChoice, entryAlternatives } from './authorization'
import type { LiveAccount, LivePolicy } from './contracts'
import type { ExecutionFeed } from './useExecution'

const policy: LivePolicy = {
  budgetUsdt: '300',
  orderCapUsdt: '25',
  maxPositions: 2,
  maxLeverage: '1',
  maxSpreadBps: '3',
  maxBasisBps: '10',
  maxSlippageBps: '5',
  maxQuoteAgeMs: 800,
  symbols: [],
  universe: 'campaign',
}
const allocated = {
  manualUsdt: '40', monitorUsdt: '60', manualUsedUsdt: '0', monitorUsedUsdt: '0',
  manualAvailableUsdt: '40', monitorAvailableUsdt: '60',
}
const account: LiveAccount = {
  allocation: allocated,
  id: 'desk',
  alias: 'Desk',
  venue: 'bybit',
  environment: 'testnet',
  mode: 'observe',
  connected: true,
  equity: null,
  available: null,
  unrealizedPnl: null,
  realizedPnl: null,
  accountTag: null,
  lastReconciledMs: null,
  lastSignalMs: null,
  error: null,
  policy: null,
  campaignPolicy: {
    source: 'algomaker',
    campaignId: 'campaign-a',
    researchRequestId: 'r-a',
    policyRef: 'a'.repeat(64),
    policy,
    balanceCap: 'availableAtAuthorization',
  },
  positions: [],
  orders: [],
  fills: [],
  funding: [],
  activity: [],
}

function render(properties: Partial<LiveAccount> = {}, researchCampaign?: string) {
  const execution = {
    busy: false,
    readError: '',
    status: { live: { workerHeartbeatMs: Date.now() } },
  } as ExecutionFeed
  return renderToStaticMarkup(
    <CampaignAuthorization
      account={{ ...account, ...properties }}
      execution={execution}
      research={researchCampaign ? { requestId: 'r-a', campaignId: researchCampaign } : undefined}
    />,
  )
}

describe('campaign execution authorization', () => {
  it('shows the signed BingX margin distinctly from the amount available for all positions', () => {
    const fixed: LivePolicy = { ...policy, positionSizing: 'margin_per_slot', marginPerSlotUsdt: '20',
      maxPositions: 5, budgetUsdt: '78', orderCapUsdt: '20' }
    const proposal = { ...account.campaignPolicy!, policy: fixed }
    const markup = render({ venue: 'bingx', campaignPolicy: proposal })
    expect(markup).toContain('<dt>Margem total do Monitor</dt><dd>78 USDT</dd>')
    expect(markup).toContain('<dt>Margem por posição</dt><dd>20 USDT</dd>')
    expect(markup).toContain('quantas vagas podem ser abertas com a margem completa')
    expect(render({ campaignPolicy: proposal })).not.toContain('<dt>Margem por posição</dt>')
    expect(render({ venue: 'bingx', campaignPolicy: { ...proposal, policy: { ...fixed, marginPerSlotUsdt: '0' } } }))
      .not.toContain('<dt>Margem por posição</dt>')
  })
  it('shows the current BingX side leverage when the policy does not carry a leverage cap', () => {
    const { maxLeverage: _legacyMaxLeverage, ...base } = policy
    const current: LivePolicy = { ...base, positionSizing: 'margin_per_slot', useVenueLeverage: true,
      maxPositions: 5, bingxEntrySpreadCapBps: '15' }
    const markup = render({ venue: 'bingx', campaignPolicy: { ...account.campaignPolicy!, policy: current } })
    expect(markup).toContain('<dt>Alavancagem</dt><dd>Vigente na BingX por lado e contrato</dd>')
    expect(markup).toContain('<dt>Spread máximo de entrada no livro da BingX</dt><dd>15 bps</dd>')
    expect(markup).not.toContain('undefined×')
  })
  it('shows the total margin and the margin per slot for both the proposal and the authorized policy', () => {
    const margin = { ...policy, positionSizing: 'margin_per_slot', budgetUsdt: '1000',
      orderCapUsdt: '100', maxPositions: 10, maxLeverage: '10' } as const
    for (const venue of ['bingx', 'bybit'] as const) {
      for (const html of [
        render({ venue, campaignPolicy: { ...account.campaignPolicy!, policy: margin } }),
        render({ venue, mode: 'live', policy: margin }),
      ]) {
        expect(html).toContain('<dt>Margem total do Monitor</dt><dd>1000 USDT</dd>')
        expect(html).toContain('<dt>Margem máxima por vaga</dt><dd>100 USDT</dd>')
        expect(html).toContain('alavancagem vigente do lado do contrato')
      }
    }
    expect(render()).toContain('<dt>Máximo por ordem</dt><dd>25 USDT</dd>')
  })
  it('distinguishes required contract leverage from a live cap in proposals and authorizations', () => {
    for (const [terms, label, value] of [
      [{ maxLeverage: '5', exactLeverage: true }, 'exigida', '5'],
      [{ maxLeverage: '5' }, 'máxima', '5'],
      [{ maxLeverage: '10', requireLeverage10x: true }, 'exigida', '10'],
    ] as const) {
      const limits = { ...policy, ...terms }
      for (const markup of [
        render({ campaignPolicy: { ...account.campaignPolicy!, policy: limits } }),
        render({ mode: 'live', policy: limits }),
      ]) {
        expect(markup).toContain(`<dt>Alavancagem ${label} por contrato</dt><dd>${value}×</dd>`)
      }
    }
  })
  it('offers the published Bybit Market mode, initially selecting IOC in Settings and research', () => {
    const published = { ...account.campaignPolicy!, marketEntryRef: 'c'.repeat(64) }
    for (const campaign of [undefined, published.campaignId]) {
      const html = render({ campaignPolicy: published }, campaign)
      expect(html).toContain('value="' + published.policyRef + '" selected="">Limite IOC')
      expect(html).toContain('value="' + published.marketEntryRef + '">A mercado')
      expect(html).not.toContain('GTC passiva + Chase')
    }
    for (const marketEntryRef of [undefined, 'unavailable', published.policyRef]) {
      expect(render({ campaignPolicy: { ...published, marketEntryRef } })).not.toContain('Modo de entrada do Monitor')
    }
    const reason = 'A tolerância da campanha está abaixo do mínimo da Bybit para entradas a mercado.'
    const unavailable = render({ campaignPolicy: { ...account.campaignPolicy!, marketEntryUnavailableReason: reason } })
    expect(unavailable).toContain(reason)
    expect(unavailable).toContain('Arm Bybit execution')
    const bybitMarket: LivePolicy = { ...policy, bybitEntryMode: 'market' }
    for (const html of [
      render({ mode: 'live', policy: bybitMarket }),
      render({ campaignPolicy: { ...account.campaignPolicy!, policy: bybitMarket } }, published.campaignId),
    ]) {
      expect(html).toContain('<dt>Entrada do Monitor</dt><dd>A mercado</dd>')
      expect(html).not.toContain('Modo de entrada do Monitor')
    }
    expect(render({ mode: 'live', policy, campaignPolicy: published })).toContain('suspenda as entradas')
  })
  it('keeps GTC, FOK and Chase bound to distinct BingX proposals', () => {
    const published = { ...account.campaignPolicy!, marketEntryRef: 'b'.repeat(64), passiveChaseRef: 'c'.repeat(64),
      gtcEntryRef: 'd'.repeat(64), fokEntryRef: 'e'.repeat(64) }
    const a = { ...account, venue: 'bingx' as const, campaignPolicy: published, bingxOrderTypes: true }
    const html = render(a)
    for (const label of ['Order Type', 'Time in Force', 'Limite IOC', 'Limite GTC', 'Limite FOK'])
      expect(html).toContain(label)
    expect(html).not.toContain('Ajuste de preço')
    const { scope } = campaignEntryChoice(a, published, null, null)
    for (const [mode, ref] of [['limit_gtc', published.gtcEntryRef], ['fok', published.fokEntryRef]] as const) {
      const { signed } = campaignEntryChoice(a, published, null, { scope, mode })
      expect(signed?.policyRef).toBe(ref)
      expect(signed?.policy.bingxEntryMode).toBe(mode)
    }
    expect(entryAlternatives('bingx', { ...published, fokEntryRef: published.gtcEntryRef })).toEqual([])
    expect(entryAlternatives('bybit', published).some(p => p.policy.bingxEntryMode)).toBe(false)
  })

  it('binds each BingX entry mode to its own proposal and previews the correct execution terms', () => {
    const published = { ...account.campaignPolicy!, marketEntryRef: 'c'.repeat(64), passiveChaseRef: 'b'.repeat(64) }
    for (const campaign of [undefined, published.campaignId]) {
      const html = render({ venue: 'bingx', campaignPolicy: published }, campaign)
      expect(html).toContain('value="' + published.policyRef + '" selected="">Limite IOC')
      expect(html).toContain('value="' + published.marketEntryRef + '">A mercado')
      expect(html).toContain('value="' + published.passiveChaseRef + '">GTC passiva + Chase')
    }
    const options = entryAlternatives('bingx', published)
    const market = options.find(option => option.policyRef === published.marketEntryRef)!
    const chase = options.find(option => option.policyRef === published.passiveChaseRef)!
    expect(market.policy).toEqual({ ...policy, bingxEntryMode: 'market' })
    expect(chase.policy).toEqual({ ...policy, bingxEntryMode: 'passive_gtc_chase' })
    const preview = render({ venue: 'bingx', campaignPolicy: market })
    expect(preview).toContain('<dt>Entrada do Monitor</dt><dd>A mercado</dd>')
    expect(preview).toContain('Slippage na verificação do livro')
    expect(preview).not.toContain('Modo de entrada do Monitor')
    expect(render({ venue: 'bingx', campaignPolicy: chase })).not.toContain('Modo de entrada do Monitor')
    expect(entryAlternatives('bingx', { ...published, marketEntryRef: published.passiveChaseRef })).toEqual([])
    expect(entryAlternatives('bingx', { ...published, passiveChaseRef: '-' })).toEqual([
      expect.objectContaining({ policyRef: published.marketEntryRef }),
    ])
  })
  it('explains why the BingX Market option is unavailable even when passive Chase is offered', () => {
    const marketEntryUnavailableReason = 'Atualize o executor BingX para usar Market Order.'
    const published = { ...account.campaignPolicy!, passiveChaseRef: 'b'.repeat(64), marketEntryUnavailableReason }
    const markup = render({ venue: 'bingx', campaignPolicy: published }, published.campaignId)
    expect(markup).toContain(marketEntryUnavailableReason)
    expect(markup).toContain('GTC passiva + Chase')
    expect(markup).not.toContain('>A mercado</option>')
    expect(render({ venue: 'bingx', campaignPolicy: { ...published, marketEntryRef: 'c'.repeat(64) } }))
      .not.toContain(marketEntryUnavailableReason)
  })
  it('labels the IOC in a blocked BingX preview without enabling authorization', () => {
    const campaignPolicyError = 'Atualize o executor BingX para aplicar a margem fixa por posição.'
    const campaignPolicyPreview = { ...account.campaignPolicy!, marketEntryRef: 'c'.repeat(64), passiveChaseRef: 'b'.repeat(64),
      policy: { ...policy, positionSizing: 'margin_per_slot', marginPerSlotUsdt: '20', maxPositions: 5 } } as const
    for (const campaign of [undefined, campaignPolicyPreview.campaignId]) {
      const markup = render({ venue: 'bingx', campaignPolicy: null, campaignPolicyPreview, campaignPolicyError }, campaign)
      expect(markup).toContain('<dt>Entrada na prévia do Monitor</dt><dd>Limite IOC</dd>')
      expect(markup).toContain(campaignPolicyError)
      expect(markup).toContain('value="' + campaignPolicyPreview.marketEntryRef + '">A mercado')
      expect(markup).toContain('value="' + campaignPolicyPreview.passiveChaseRef + '">GTC passiva + Chase')
      const label = campaign ? 'Iniciar live na BingX' : 'Arm BingX execution'
      expect(markup).toContain(`class="st-action st-action-accent" disabled="">${label}</button>`)
      expect(markup).not.toContain('Observe signals')
    }
  })
  it('holds the planned alternative until its signed policy is available for the same account and campaign', () => {
    const bingx = { ...account, venue: 'bingx' } as const
    const published = account.campaignPolicy!
    const review = { ...published, marketEntryRef: 'c'.repeat(64), passiveChaseRef: 'b'.repeat(64) }
    const { scope } = campaignEntryChoice(bingx, null, review, null)
    for (const [mode, policyRef, key] of [
      ['market', review.marketEntryRef, 'marketEntryRef'],
      ['passive_gtc_chase', review.passiveChaseRef, 'passiveChaseRef'],
    ] as const) {
      const choice = { scope, mode }
      expect(campaignEntryChoice(bingx, null, review, choice)).toMatchObject({ selected: { policyRef }, signed: null })
      expect(campaignEntryChoice(bingx, published, review, choice)).toMatchObject({ selected: { policyRef }, signed: null })
      expect(campaignEntryChoice(bingx, published, null, choice)).toMatchObject({ mode, selected: null, signed: null })
      expect(campaignEntryChoice(bingx, { ...published, [key]: policyRef }, review, choice))
        .toMatchObject({ selected: { policyRef }, signed: { policyRef } })
      const renewedRef = 'd'.repeat(64)
      expect(campaignEntryChoice(bingx, { ...published, [key]: renewedRef }, null, choice))
        .toMatchObject({ selected: { policyRef: renewedRef }, signed: { policyRef: renewedRef } })
      expect(campaignEntryChoice({ ...bingx, id: 'another' }, review, null, choice))
        .toMatchObject({ selected: { policyRef: review.policyRef }, signed: { policyRef: review.policyRef } })
      expect(campaignEntryChoice(bingx, { ...review, campaignId: 'another' }, null, choice))
        .toMatchObject({ selected: { policyRef: review.policyRef }, signed: { policyRef: review.policyRef } })
    }
    const markup = render({ venue: 'bingx', campaignPolicy: published, campaignPolicyPreview: review }, review.campaignId)
    expect(markup).toContain('value="' + review.marketEntryRef + '">A mercado')
    expect(markup).toContain('value="' + review.passiveChaseRef + '">GTC passiva + Chase')
    for (const other of [{ ...review, researchRequestId: 'another' }, { ...review, policyRef: 'f'.repeat(64) }]) {
      expect(render({ venue: 'bingx', campaignPolicy: published, campaignPolicyPreview: other }))
        .not.toContain('Modo de entrada do Monitor')
    }
  })
  it('keeps the actual authorized entry mode when a matching preview still has alternatives', () => {
    const proposal = account.campaignPolicy!
    const markup = render({ venue: 'bingx', mode: 'live', policy: { ...policy, bingxEntryMode: 'market' },
      campaignPolicyPreview: { ...proposal, passiveChaseRef: 'b'.repeat(64) } })
    expect(markup).toContain('<dt>Entrada do Monitor</dt><dd>A mercado</dd>')
    expect(markup).not.toContain('Modo de entrada do Monitor')
  })
  it('offers an explicit passive Chase choice only for the current BingX proposal', () => {
    const published = { ...account.campaignPolicy!, passiveChaseRef: 'b'.repeat(64) }
    const markup = render({ venue: 'bingx', campaignPolicy: published })
    expect(markup).toContain('Modo de entrada do Monitor')
    expect(markup).toContain('GTC passiva + Chase')
    expect(markup).toContain('selected="">Limite IOC')
    expect(render({ campaignPolicy: published })).not.toContain('Modo de entrada do Monitor')
    expect(render({ venue: 'bingx', campaignPolicy: { ...published, passiveChaseRef: undefined } }))
      .not.toContain('Modo de entrada do Monitor')
    expect(render({ venue: 'bingx', mode: 'live', policy: { ...policy, bingxEntryMode: 'passive_gtc_chase' } }))
      .toContain('0,20% abaixo do bid')
  })
  it('shows BingX market entry and the selected 3R profit execution independently', () => {
    const bracket = { ...policy, exitMode: 'sweep_wick_3r' } as const
    const fixed = render({ venue: 'bingx', mode: 'live', policy: bracket })
    expect(fixed).toContain('Limite IOC')
    expect(fixed).toContain('alvo limite GTC fixo')
    const chase = render({ venue: 'bingx', mode: 'live', policy: { ...bracket, bingxEntryMode: 'market', bingxExitMode: 'gtc_chase' } })
    expect(chase).toContain('A mercado')
    expect(chase).toContain('Stop no extremo do candle da Bybit')
    expect(chase).toContain('Stop a mercado · ao atingir o alvo, GTC com Chase contínuo')
    expect(chase).toContain('Slippage na verificação do livro')
  })
  it('shows saved methods and protection for the matched BingX campaign before and after authorization', () => {
    const bracket = { ...policy, exitMode: 'sweep_wick_3r' } as const
    const campaignPolicy = { ...account.campaignPolicy!, policy: bracket, passiveChaseRef: 'b'.repeat(64),
      monitorExecution: {
        entry: { mode: 'market' }, exit: { mode: 'chase_continuous', expirySeconds: 30, maxAttempts: 2 },
        protection: { stop: { mode: 'atr', multiple: 2 }, target: { mode: 'roi', multiple: 40 } },
      },
    } as const
    const bound = { venue: 'bingx', campaignId: 'campaign-a', researchRequestId: 'r-a' } as const
    const pauseReason = 'Pesquisa pausada nesta conta. Retome a campanha em Actions para autorizar o Monitor.'
    const paused = render({ ...bound, mode: 'live', policy: bracket, campaignPolicy: null,
      campaignPolicyPreview: campaignPolicy, campaignPolicyError: pauseReason })
    for (const markup of [
      render({ ...bound, campaignPolicy }),
      render({ ...bound, campaignPolicy: null, campaignPolicyPreview: campaignPolicy }),
      render({ ...bound, mode: 'live', policy: bracket, campaignPolicy }),
      paused,
    ]) {
      expect(markup).toContain('<dt>Entrada do Monitor</dt><dd>Market Order</dd>')
      expect(markup).toContain('<dt>Execução do Take Profit</dt><dd>Chase Order contínuo · 2 reajustes · 30 s</dd>')
      expect(markup).toContain('Stop · 2× ATR14 / Alvo · +40% ROI · stop a mercado')
      expect(markup).not.toMatch(/alvo a 3R|Modo de entrada do Monitor/)
    }
    expect(paused).toContain(pauseReason)
    for (const markup of [
      render({ ...bound, mode: 'draining', policy: bracket, campaignPolicy }),
      render({ ...bound, mode: 'live', policy: bracket, campaignPolicy, researchRequestId: 'other' }),
    ]) {
      expect(markup).toContain('alvo a 3R')
      expect(markup).not.toContain('+40% ROI')
    }
  })
  it('shows the price protections applied by the selected venue', () => {
    const proposal = { ...account.campaignPolicy!, policy: { ...policy, maxSpreadBps: '20' } }
    expect(render({ campaignPolicy: proposal })).toMatch(/Spread máximo no livro da Bybit<\/dt><dd>20 bps/)
    expect(render({ mode: 'live', campaignPolicy: proposal, policy: { ...policy, maxSpreadBps: '4' } }))
      .toMatch(/Spread máximo no livro da Bybit<\/dt><dd>4 bps/)
    expect(render()).toContain('Diferença máxima entre mercados')
    expect(render({ bingxSpreadWarningBps: '5' })).toContain('Spread máximo no livro da Bybit')
    expect(render({ venue: 'bingx' })).toContain('Spread máximo no livro da BingX')
    expect(render({ venue: 'bingx', bingxSpreadWarningBps: null })).toContain('Aguardando confirmação do executor')
    const advisory = { venue: 'bingx', bingxSpreadWarningBps: '5' } as const
    for (const markup of [render(advisory), render({ ...advisory, mode: 'live', policy })]) {
      expect(markup).toContain('Spread no livro da BingX')
      expect(markup).toContain('Informativo · aviso acima de 5 bps')
      expect(markup).not.toContain('Spread máximo')
      expect(markup).not.toContain('Diferença máxima entre mercados')
      expect(markup).toContain('Slippage máximo')
    }
    const capped = render({ ...advisory, mode: 'live', policy: { ...policy, bingxEntrySpreadCapBps: '6' } })
    expect(capped).toContain('Spread máximo de entrada no livro da BingX')
    expect(capped).toContain('6 bps')
    expect(capped).not.toContain('Informativo')
  })
  it('keeps the Bybit token visible in research and Settings while the selected campaign is paused', () => {
    for (const scope of [undefined, 'campaign-a']) {
      const markup = render({ campaignPolicy: null, campaignPolicyPreview: account.campaignPolicy,
        campaignPolicyError: 'Resume the research campaign before opening new live positions.' }, scope)
      expect(markup).toMatch(/<input(?=[^>]*type="password")(?![^>]*(?:disabled|readonly))[^>]*>/i)
      expect(markup).toMatch(/<button[^>]*disabled[^>]*>(?:Iniciar live na Bybit|Arm Bybit execution)/)
      expect(markup).toContain('Campanha pausada.')
      expect(markup).toContain('em Actions')
    }
  })
  it('rejects a mismatched or malformed preview before collecting a token', () => {
    const preview = account.campaignPolicy!
    for (const value of [{ ...preview, researchRequestId: 'another' }, { ...preview, policyRef: '-' },
      { ...preview, campaignId: 'previous' }]) {
      expect(render({ campaignPolicy: null, campaignPolicyPreview: value }, 'campaign-a')).not.toContain('type="password"')
    }
  })
  it('requires the target worker heartbeat even if the shared executor is current', () => {
    const waiting = render({ workerHeartbeatMs: null })
    expect(waiting).toContain('Aguardando heartbeat do executor da Bybit')
    expect(waiting).toMatch(/<button[^>]*disabled[^>]*>Arm Bybit execution/)
    expect(render({ workerHeartbeatMs: Date.now() })).toMatch(/<button(?![^>]*disabled)[^>]*>Arm Bybit execution/)
  })
  it('presents AlgoMaker values as read-only and requires local operator consent', () => {
    const markup = render({}, 'campaign-a')
    expect(markup).toContain('Política de execução · AlgoMaker')
    expect(markup).toContain('300 USDT')
    expect(markup).toContain('25 USDT')
    expect(markup).toContain('Aprovados na campanha Bybit Linear')
    expect(markup).toContain('type="password"')
    expect(markup).toContain('type="checkbox"')
    expect(markup).not.toContain('type="number"')
    expect(markup).not.toContain('name="symbols"')
  })
  it('cannot authorize from an old manual limit, missing policy or different campaign', () => {
    for (const markup of [
      render({ policy, campaignPolicy: null }),
      render({ policy, campaignPolicy: undefined }),
      render({}, 'campaign-b'),
      render({ campaignPolicy: { ...account.campaignPolicy!, researchRequestId: 'another-request' } }, 'campaign-a'),
    ]) {
      expect(markup).not.toContain('type="password"')
      expect(markup).not.toContain('type="checkbox"')
      expect(markup).toContain('Aguardando a política')
    }
  })
  it('requires a positive Monitor allocation before arming an account, including existing registrations', () => {
    for (const allocation of [null, { ...allocated, monitorUsdt: '0' }]) {
      const markup = render({ allocation })
      expect(markup).toContain('Defina uma parcela positiva')
      expect(markup).not.toContain('Arm Bybit execution')
      expect(render({ allocation, mode: 'live', policy })).toContain('Disarm entries')
    }
  })
  it('keeps legacy live disarming available if the AlgoMaker proposal is missing', () => {
    const markup = render({ policy, mode: 'live', campaignPolicy: null, authorizedPolicyRef: null })
    expect(markup).toContain('Política autorizada')
    expect(markup).toContain('Disarm entries')
    expect(markup).not.toContain('Política de execução · AlgoMaker')
  })
})
