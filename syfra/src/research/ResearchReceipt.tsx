import { WhatIfReport, formatProof } from './WhatIfReport'
import { MiningReport } from './MiningReport'
import { researchStatusLabel } from './session'
import { describeAgent } from './agentSettings'
import type { ResearchSession, WorkerControls } from './useResearch'
import type { PaperPortfolio } from '../strategies/data/portfolio'
import { occPreset, sweepV6Preset, mssPreset, smaExitMode, smaPreset, type OmexMarketHistoryPerspective, type OmexPositionFlowPerspective,
  type OmexStudySummary, type ResearchRequest } from './contract'
import type { PaperWallets } from '../execution/contracts'
import { leverageLabel, venueName } from '../execution/presentation'
import { conflictingDestination, describeTarget, mssSimulationWallet, requestTarget, researchCanAuthorize, targetAccount } from './target'
import { paperOrderLabel } from '../execution/paperOrderModes'
import { ExecutionTable } from '../execution/ExecutionTable'
import { StockReport, StockStudies } from './StockReport'
import { marketTitle, stockMarket, stockUniverse, stockVenue } from './stockUniverse'

const cohortLabel = { complete: 'Completa', partial: 'Parcial', insufficient: 'Insuficiente' }
const marketHistoryLabel: Record<OmexMarketHistoryPerspective, string> = {
  as_known: 'Histórico com horário original de disponibilidade',
  reconciled: 'Histórico REST reconciliado · disponibilidade na época da decisão sem comprovação',
  mixed: 'Registros com horário original e histórico REST reconciliado sem comprovação de disponibilidade',
}
const positionFlowLabel: Record<OmexPositionFlowPerspective, string> = {
  as_known: 'Histórico com horário de disponibilidade na decisão',
  reconciled: 'Histórico reconciliado · disponibilidade na época da decisão sem comprovação',
  mixed: 'Histórico reconciliado e registros com horário de disponibilidade · consulte o relatório',
  unavailable: 'Histórico indisponível no período',
}
const count = new Intl.NumberFormat('pt-BR')

export function ResearchProfileDetails({ record }: { record: ResearchRequest }) {
  const p = record.profile
  if (!p) return null
  const sma = p.preset === smaPreset
  const mss = p.preset === mssPreset
  const omex = p.intent === 'start_research'
  const stocks = omex ? undefined : stockUniverse(p.stockUniverse)
  const source = stocks ? stockVenue[stocks.source] : 'Bybit'
  const market = stockMarket[stocks?.source ?? 'bybit']
  const search = omex ? undefined : p.technicalSearch
  const v6 = p.preset === sweepV6Preset
  const occ = p.preset === occPreset
  const ruleExit = 'exitMode' in p && p.exitMode === 'signal_exit'
  const reversing = ruleExit || ('exitMode' in p && p.exitMode === 'stop_and_reverse')
  const native = !omex && p.nativeStrategy
  const legacyPaper = !omex && record.receipt && !record.receipt.defaultBacktestLeverage &&
    p.backtestSizing !== 'available_equity' && (p.paperExecution?.leverage ?? 1) !== 1
  const proof = record.receipt?.model?.provenance
  const n = !omex && occ ? p.strategyParameters?.ema_period : undefined
  const periods = Array.isArray(n) ? n : [Number(n)]
  const strategy = occ ? 'OCC EMA Original · QuantInsight 1.0.0' : reversing ? p.preset : v6 ? 'Sweep V6-A · QuantInsight' : omex ? 'Clusters OMEX + Position Flow + MSS' : sma
    ? 'SMA Crossover Long + RSI MA · QuantInsight 1.0.0' : mss
      ? 'Market Structure Shift Independente · QuantInsight 1.0.0' : 'Liquidity Sweep · QuantInsight'
  const fields = [
    ['preset', 'Estratégia', native ? 'AlgoMaker · ' + (native.indicators.map(i => i.code).join(' + ') || 'OHLCV') : strategy],
    ...(native ? [['nativeStrategy','Regras de entrada e saída',JSON.stringify(native)]] : []),
    ['venue', 'Mercado', market],
    [stocks ? 'stockUniverse' : 'symbolUniverse', 'Universo', stocks ? marketTitle[stocks.marketClass] + ' em USDT' : p.symbols?.join(', ') ?? (omex
      ? 'Contratos do histórico OMEX' : 'Todos os perpétuos cripto USDT do catálogo')],
    ...(stocks ? [
      ['stockUniverse', 'Origem do sinal', source + ' · LAST'],
      ['stockUniverse', 'Preços de execução solicitados', stockVenue[stocks.destination] + ' · ' + (stocks.environment ?? 'Ambiente pendente')],
      ['stockUniverse', 'Contagem do prazo', 'Candles negociáveis fechados na fonte'],
    ] : []),
    ...(omex ? [] : [
      ['initialCapitalUsdt', 'Capital por backtest', p.initialCapitalUsdt + ' USDT'],
      ...(p.backtestLeverage ? [
        ['backtestLeverage', 'Alavancagem do Factory', p.backtestLeverage.mode === 'venue_snapshot'
          ? 'BingX congelada por contrato e lado' : p.backtestLeverage.mode === 'fixed_leverage'
            ? p.backtestLeverage.multiplier + '× fixa' : '1× sem alavancagem'],
        ['backtestLeverage', 'Liquidação simulada', 'AlgoMaker · margem isolada · LAST da ' + source],
        ['backtestLeverage', 'Revisão da política', p.backtestLeverage.source.slice(0, 12)],
      ] : [
        ['backtestLeverage', 'Alavancagem do Factory', legacyPaper
          ? p.paperExecution?.leverage + '× · perfil Paper anterior' : '1× · padrão'],
      ]),
      ['minProfitFactorExclusive', 'PF líquido', '> ' + p.minProfitFactorExclusive],
      ...(record.destinationReference ? [
        ['exitPolicy', 'Alavancagem BingX por lado', record.destinationCoverage ?? 'Indisponível'],
        ...(record.destinationReplayGap ? [
          ['exitPolicy', 'Mineração', !p.exitPolicy && p.backtestLeverage ? market : market + ' · distância de ROI preservada'],
          ['exitPolicy', 'Validação de execução', record.destinationReplayGap + ' Sem autorização Live.'],
        ] : []),
        ['exitPolicy', 'Referência atual aplicada ao histórico', record.destinationReference.id],
        ['exitPolicy', 'SHA-256 da captura', record.destinationReference.sha256],
      ] : []),
      ...(p.exitPolicy ? [
        ['exitPolicy', 'Base histórica do ROI', p.exitPolicy.history?.mode === 'destination_distance'
          ? p.backtestLeverage?.mode === 'venue_snapshot' ? 'Mesma captura para o nominal e o alvo'
            : 'Distância equivalente · alavancagem de referência, sem simular a economia do destino' : 'Margem simulada'],
        ...Object.entries({ padrão: p.exitPolicy, ...p.exitPolicy.variants }).flatMap(([name, rule]) =>
          !rule.takeProfit ? [] : [['exitPolicy', name.toUpperCase(), rule.takeProfit.enabled
            ? 'TP ' + rule.takeProfit.roiPct + '% ROI bruto · margem inicial · ' + (rule.takeProfit.triggerPrice ?? 'last').toUpperCase()
              + (rule.timeExit?.enabled === false ? ' · sem prazo' : ' · primeiro entre TP e prazo') + ' · 100% a mercado'
            : 'Somente temporal']]),
      ] : []),
      ...(p.whatIf?.tests.map((rule,i) => ['whatIf', 'WhatIf ' + (i+1),
        formatProof(rule) + ' · ' + (record.receipt?.whatIf?.executor ?? 'Aguardando recibo')]) ?? []),
      ['maxDrawdownPctInclusive', 'Drawdown máximo', (p.drawdownComparison === 'lt' ? '< ' : '≤ ') + p.maxDrawdownPctInclusive + '%'],
      ['factoryCpuCores', 'Factory', p.factoryCpuCores + ' núcleos · ' + p.factoryCpuCores + ' workers'],
    ]),
    ...(!omex && p.mining ? [
      ['mining', 'Modalidade', ({ backtest: 'Backtest', optimization: 'Otimização', robustness: 'Robustez',
        full_mining: 'Mineração completa' })[p.mining.mode]],
      ...(p.mining.mode === 'backtest' ? [] : [
        ['mining', 'Formação', `${p.mining.trainDays} dias de treino inicial · ${p.mining.folds} validações de ${p.mining.validationDays} dias`],
      ]),
      ...(['robustness','full_mining'].includes(p.mining.mode) ? [
        ['mining', 'Monte Carlo', `${p.mining.simulations} simulações · blocos de ${p.mining.blockDays} dias · semente ${p.mining.seed}`],
        ['mining', 'Estresse de custos e atraso', p.mining.requireStress ? 'Mediana positiva obrigatória' : 'Informativo'],
      ] : []),
    ] : []),
    ...(search ? [
      ['technicalSearch', 'Treino anterior ao teste', search.trainingDays + ' dias UTC completos'],
      ['technicalSearch', 'Confirmações técnicas', [
        ...search.emaPeriods.map((n) => 'EMA ' + n),
        ...search.rsiPeriods.map((n) => 'RSI ' + n),
        ...(search.nativeEntries || []).map((e) => e.label),
      ].join(', ')],
      ...(search.compareSweep ? [['technicalSearch', 'Referência', 'Sweep isolado com a mesma saída']] : []),
    ] : []),
    ...(!omex && !mss && p.maxPositions !== undefined ? [['maxPositions', 'Posições simultâneas', String(p.maxPositions)]] : []),
    ['timeframe', 'Série', omex ? 'Bybit LAST 15m · estrutura 2h' : (p.timeframe ?? '15m') + ' · LAST'],
    ...(omex ? [
      ['preset', 'Zonas', 'Clusters publicados do heatmap OMEX com bordas e pivô 2h fixados antes do toque'],
      ['preset', 'Rejeição', 'O pavio atravessa a zona e o candle fecha de volta além da borda de origem'],
      ['preset', 'Continuação', 'Dois fechamentos 15m consecutivos além da borda na direção da continuação, após o toque'],
      ['preset', 'Autorizações', 'Contexto 2h conhecido no fechamento da reação ou fechamento 2h posterior que rompe o pivô fixado'],
      ['preset', 'Filtros comparados', 'Base · funding · Position Flow · funding e Position Flow'],
      ['preset', 'Spread na admissão', 'Até 15 bps pelo BBO observado da Bybit'],
      ['trainingDays', 'Amostra de treino', p.trainingDays + ' dias UTC anteriores ao teste'],
    ] : sma ? [
      ['entryRule', 'Compra', 'SMA50 cruza acima da SMA100 com RSI14 de Wilder acima da média de 200 valores do RSI'],
      ['exitMode', 'Saída', 'R = 2 ATR14 · alvo 3R · breakeven 1R · níveis fixados no fechamento do sinal'],
      ['exitMode', 'Ativação do stop e alvo', 'No fechamento do candle seguinte de 2h'],
      ['exitMode', 'Versão da política', smaExitMode],
      ['feeBps', 'Taxa por lado', p.feeBps + ' bps'],
      ['slippageBps', 'Slippage por lado', p.slippageBps + ' bps'],
    ] : occ ? [
      ['strategyParameters', 'EMA de abertura e fechamento', periods.join(', ') + (p.mining
        ? (p.mining.mode === 'full_mining' ? ' · até uma EMA por contrato, congelada antes do OOS' : ' · somente diagnóstico')
        : ' · apenas o primeiro período pode ir para Paper')],
      ['entryRule', 'Sinal', 'AlgoMaker · QI_OCC_EMA · cruzamento confirmado LONG e SHORT'],

    ] : reversing ? [
      ['strategyParameters', 'Parâmetros do sinal', JSON.stringify(p.strategyParameters)],
    ] : mss ? [
      ['strategyParameters', 'Perfil do sinal', 'Balanced · confirmação no fechamento'],
      ['strategyParameters', 'Entrada', 'Apenas sinais válidos · compra com bullish_mss · venda com bearish_mss'],
      ['preset', 'Deduplicação', 'Um sinal por campanha, contrato e fechamento, inclusive após reinício'],
      ['backtestSizing', 'Dimensionamento do backtest', '100% do patrimônio disponível por entrada, com capitalização a cada operação'],
      ['exitBars', 'Saídas testadas', '8 e 16 barras'],
    ] : v6 ? [
      ['preset', 'Entrada', 'Veto direcional · corpo contrário e fechamento na metade adversa do candle em ticks'],
      ['sweepExits', 'Saídas testadas', p.sweepExits === 'timed' ? 'T8 e T16' :
        (p.sweepExits ?? 'all') === 'all' ? 'T8, T16 e 3R no pavio' : (p.sweepExits ?? 'all')],
      ['minClosedTrades', 'Trades encerrados OOS', p.minClosedTrades == null ? 'Sem piso' : 'Mínimo de ' + p.minClosedTrades],
      ['observeV6B', 'Memória V6-B', p.observeV6B ? 'Somente observação' : 'Desligada'],
      ['preset', 'Disponibilidade', 'Histórico REST reconciliado · publicação simulada no fechamento'],
    ] : [
      ['zoneSource', 'Fonte', 'Pivôs de preço'],
      ['entryRule', 'Entrada', 'Pavio atravessa a zona inferior e fecha acima para compra, com regra simétrica para venda'],
      ['priority', 'Seleção da zona', 'Maior contagem de pivôs sobrepostos, com desempate pela distância à abertura'],
      p.exitMode === 'sweep_wick_3r'
        ? ['exitMode', 'Saída', 'Stop no extremo do candle de sweep · alvo a ' + (p.riskRewardMultiple ?? 3) + 'R do preço executado']
        : ['exitBars', 'Saídas', '8 e 16 barras'],
    ]),
    ...(omex || mss ? [] : p.backtestSizing === 'available_equity' ? [
      ['backtestSizing', 'Dimensionamento do backtest', '100% do patrimônio disponível por entrada, com reinvestimento, reserva da taxa e ajuste ao lote'],
    ] : p.paperExecution?.positionSizing === 'margin_per_slot' ? [] : [
      ['fixedQuoteUsdt', 'Nominal por entrada no backtest', (p.fixedQuoteUsdt ?? 250) + ' USDT'],
    ]),
    ...(!omex && reversing ? [
      ruleExit ? ['exitMode','Saída por sinal','Encerra na abertura seguinte · sem reentrada na mesma barra']
        : ['exitMode', 'Stop and Reverse', 'Factory na abertura seguinte · Paper após zerar e validar a nova entrada'],
      ['exitMode', 'Política de posição', String(proof?.positionPolicy ?? 'Stop and Reverse') + ' · sem piramidagem'],
      ['preset', 'Contabilidade histórica', 'Factory · ' + String(proof?.accounting ?? 'stop_and_reverse@1.0.0')],
      ['feeBps', 'Custos por perna', p.feeBps + ' bps de taxa · ' + p.slippageBps + ' bps de slippage · funding ' + source],
    ] : []),
    ...(!omex && p.paperExecution ? [
      ['paperExecution', 'Ordens paper', 'Entrada · ' + paperOrderLabel(p.paperExecution.entryMode) +
        ' / Saída · ' + paperOrderLabel(p.paperExecution.exitMode)],
      ...((!reversing && p.exitMode) || (v6 && ['all', '3R'].includes(p.sweepExits ?? 'all')) ? [['paperExecution', 'Ordem no stop', paperOrderLabel(p.paperExecution.stopMode ?? 'market')]] : []),
      ['paperExecution', 'Dimensionamento paper', p.paperExecution.positionSizing === 'margin_per_slot'
        ? 'Margem dividida em ' + (p.maxPositions ?? 1) + ' vagas' : p.backtestSizing === 'available_equity' ? 'Margem disponível da carteira' : 'Nominal por entrada'],
      ['paperExecution', 'Alavancagem do Monitor Paper', (p.paperExecution.leverage ?? 1) + '×'],
      ...(!sma && !reversing ? [['paperExecution', 'Spread no backtest', 'Simulado · dois ticks']] : []),
      ...(p.paperExecution.maxSpreadBps != null ? [['paperExecution', 'Spread máximo na entrada',
        p.paperExecution.maxSpreadBps + ' bps · livro ' + (stocks ? stockVenue[stocks.destination] : 'Bybit')]] : []),
    ] : []),
    [
      'oosDays',
      'Período',
      (p.oosDays ?? 30) + (stocks ? ' dias solicitados · cobertura por contrato' : ' dias UTC completos fora da amostra') + (omex || mss || stocks ? '' : ' · ' +
        (occ ? count.format(5 * Math.max(...periods)) + ' candles de aquecimento' : reversing ? (proof?.warmupBars == null ? 'aquecimento definido pelo produtor' : proof.warmupBars + ' candles de aquecimento') : sma ? '1.000 candles de aquecimento' : p.timeframe === '2h' ? '32 dias de aquecimento' : '4 dias de aquecimento')),
    ],
    ...(mss && record.target?.venue === 'bingx' ? [] : [[
      'entryWindowSeconds',
      'Prazo de entrada',
      (p.entryWindowSeconds ?? 30) + (omex ? ' s a partir do fechamento que autoriza a entrada'
        : ' s após o fechamento · descartar a barra ao expirar'),
    ]]),
  ]
  return (
    <>
    <StockReport universe={stocks} preview={record.status !== 'accepted'} />
    <details className="research-profile">
      <summary>Perfil efetivo · {p.preset}</summary>
      <dl>
        {fields.map(([id, label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>
              {value} <small>{record.explicitFields?.includes(id) ? 'explícito' : 'herdado'}</small>
            </dd>
          </div>
        ))}
      </dl>
    </details>
    </>
  )
}

export function MssBingxTerms({ record }: { record: ResearchRequest }) {
  const profile = record.profile
  if (profile?.intent !== 'start_research_and_paper' || profile.preset !== mssPreset || record.target?.venue !== 'bingx') return null
  const { maxPositions, entryWindowSeconds } = profile
  return <details className="research-profile">
    <summary>Parâmetros do Monitor BingX</summary>
    <dl>
      {maxPositions !== undefined && <div><dt>Posições simultâneas</dt><dd>{maxPositions}</dd></div>}
      {record.positionSizing === 'margin_per_slot' && maxPositions !== undefined && (
        <div><dt>Margem por posição</dt><dd>1/{maxPositions} da margem dedicada ao Monitor</dd></div>
      )}
      {record.useVenueLeverage && <div><dt>Alavancagem</dt><dd>Vigente na BingX por lado e contrato</dd></div>}
      {record.bingxEntrySpreadCapBps != null && (
        <div><dt>Spread na entrada</dt><dd>≤ {record.bingxEntrySpreadCapBps} bps no livro da BingX</dd></div>
      )}
      {entryWindowSeconds !== undefined && (
        <div><dt>Prazo de entrada</dt><dd>{entryWindowSeconds} s após o fechamento</dd></div>
      )}
    </dl>
  </details>
}

export function RequestedMargin({ record }: { record: ResearchRequest }) {
  if (record.marginPerSlotUsdt === undefined) return null
  const maxPositions = record.profile?.intent === 'start_research_and_paper' ? record.profile.maxPositions : undefined
  return <>{record.marginPerSlotUsdt} USDT{maxPositions !== undefined && (
    ` · até ${maxPositions} ${maxPositions === 1 ? 'posição simultânea' : 'posições simultâneas'}`
  )}</>
}

export function OmexStudyResult({ summary, requestId }: { summary: OmexStudySummary; requestId: string }) {
  const coverageLabel = summary.coverage.length < summary.symbols
    ? `Cobertura por contrato · ${count.format(summary.coverage.length)}/${count.format(summary.symbols)}`
    : 'Cobertura por contrato'
  return <section className="research-study-results" aria-label="Resultado do estudo OMEX">
    <dl>
      <div><dt>Treino</dt><dd>{summary.trainingStart.slice(0, 10)} até {summary.oosStart.slice(0, 10)} UTC, fim exclusivo</dd></div>
      <div><dt>Fora da amostra</dt><dd>{summary.oosStart.slice(0, 10)} até {summary.oosEnd.slice(0, 10)} UTC, fim exclusivo</dd></div>
      <div><dt>Cobertura de execução</dt><dd>{cohortLabel[summary.cohortStatus]} · {count.format(summary.symbols)} contratos</dd></div>
      <div><dt>Variantes do protocolo</dt><dd>{count.format(summary.variants)}</dd></div>
      {summary.referenceVariants !== undefined && (
        <div><dt>Variantes com retorno de referência</dt><dd>{count.format(summary.referenceVariants)}</dd></div>
      )}
      {summary.marketHistoryPerspective && (
        <div><dt>Velas e funding</dt><dd>{marketHistoryLabel[summary.marketHistoryPerspective]}</dd></div>
      )}
      {summary.positionFlowPerspective && (
        <div><dt>Position Flow</dt><dd>{positionFlowLabel[summary.positionFlowPerspective]}</dd></div>
      )}
      {summary.cutoffSpreadCoverage && (
        <div><dt>Spread no corte</dt><dd>Referência OOS · {count.format(summary.cutoffSpreadCoverage.observed)} com bid/ask
          {' · '}{count.format(summary.cutoffSpreadCoverage.unverified)} sem bid/ask</dd></div>
      )}
    </dl>
    {summary.cohortStatus === 'insufficient' && summary.referenceVariants !== undefined && (
      <p>A comparação de execução requer cotações bid/ask observadas da Bybit após a autorização, na janela de admissão.</p>
    )}
    <details className="research-profile">
      <summary>{coverageLabel}</summary>
      <ExecutionTable headers={['Contrato', 'Cortes elegíveis para execução', 'Spread não validado na admissão']}
        empty={summary.coverage.length ? undefined : 'Sem cobertura por contrato no período.'}>
        {summary.coverage.map(row => <tr key={row.symbol}>
          <th scope="row">{row.symbol}</th>
          <td>{count.format(row.eligible)}</td>
          <td>{count.format(row.spreadUnverified)}</td>
        </tr>)}
      </ExecutionTable>
    </details>
    <a className="worker-link" href={'/api/strategies/research/' + requestId + '/report'} download>
      Baixar relatório completo (JSON)
    </a>
  </section>
}

export function ResearchReceipt({
  session,
  workers,
  paper,
  wallets,
}: {
  session: ResearchSession
  workers: WorkerControls
  paper: PaperPortfolio | null
  wallets?: PaperWallets | null
}) {
  if (!session.ticket) return null
  const { record, submission } = session.ticket
  const receipt = record?.receipt
  const profile = record?.profile
  const study = profile?.intent === 'start_research'
  const mss = profile?.preset === mssPreset
  const studySummary = study ? receipt?.omexStudy : undefined
  const target = requestTarget(record, submission.target)
  const conflict = conflictingDestination(record)
  const paperMss = mss && target?.venue === 'paper'
  const mssPaperWalletId = mssSimulationWallet(record, workers.readError ? null : workers.status)
  const exactLeverage = !study && profile?.requireLeverage10x
  const leverage = record?.maxLeverage ?? (exactLeverage ? '10' : undefined)
  const destination = study ? 'Estudo histórico' : paperMss
    ? mssPaperWalletId ? 'Paper · ordens simuladas' : 'Paper · backtest e sinais de referência'
    : target ? describeTarget(target, session.execution) : 'Consultando…'
  const account = !study && !conflict && target && targetAccount(target, session.execution)
  const canReviewLive = !study && !profile?.stockUniverse && record?.status === 'accepted' && !record.destinationReplayGap && target && target.venue !== 'paper'
  const control = workers.status
  const offerAuthorization = account && !session.blocked &&
    researchCanAuthorize(record, control?.campaignId, session.execution)
  const matching = control?.lastCommand?.requestId === receipt?.requestId && !!receipt
  const campaign = receipt?.campaignId || (matching ? control?.campaignId : null)
  const wallet = wallets?.wallets.find((w) => w.id === wallets.activeWalletId)
  const walletId = mssPaperWalletId ?? target?.accountId ?? wallet?.id
  const showPaperWallet = !study && !conflict && target?.venue === 'paper' && (!paperMss || !!mssPaperWalletId)
  const liveAuthorized = !study && !profile?.stockUniverse && account && account.connected && account.mode === 'live' &&
    record?.status === 'accepted' && !record.destinationReplayGap && !workers.readError &&
    !!receipt?.campaignId && control?.campaignId === receipt.campaignId &&
    account.researchRequestId === record.requestId && account.campaignId === receipt.campaignId
  const completed =
    !study &&
    record?.status === 'accepted' &&
    receipt &&
    !workers.readError &&
    control?.factory.state === 'completed' &&
    !!campaign &&
    campaign === control.campaignId
  return (
    <section className="research-receipt" aria-label="Pedido de pesquisa">
      <div className="research-receipt-head">
        <strong>/pesquisa</strong>
        <span role="status">
          {completed
            ? 'Pesquisa concluída'
            : record
              ? researchStatusLabel(record)
              : 'Aguardando recibo'}
        </span>
        <button type="button" className={offerAuthorization ? 'st-action st-action-accent' : 'worker-link'} onClick={session.review}>
          {record?.status === 'clarification'
            ? 'Responder no console'
            : offerAuthorization
              ? 'Autorizar live na ' + venueName(account.venue)
              : canReviewLive ? 'Revisar execução live' : 'Abrir pedido'}
        </button>
      </div>
      {!study && campaign && control?.available && !workers.readError && campaign !== control.campaignId &&
        <p className="research-notice">Este recibo pertence a outra campanha.</p>}
      {session.receiptMessage && <p>{session.receiptMessage}</p>}
      {session.error && <p className="research-notice" role="status">{session.error}</p>}
      <dl>
        {!study && record?.system?.defaultMode === 'observe' && (
          <div><dt>5:system</dt><dd>Health · Observe por padrão no Monitor · Shadow depende de evidências · sem autorização de execução</dd></div>
        )}
        {record?.agent && <div><dt>Agente</dt><dd>{describeAgent(record.agent)}</dd></div>}
        {receipt?.model && (
          <div>
            <dt>Motor e sinais</dt>
            <dd>
              {receipt.model.engine} {receipt.model.version} · {receipt.model.signals}
              {receipt.model.provenance && <details>
                <summary>Fontes, versões e hashes</summary>
                <pre>{JSON.stringify(receipt.model, null, 2)}</pre>
              </details>}
            </dd>
          </div>
        )}
        <div>
          <dt>
            {!conflict && (record?.target || record?.status === 'accepted') ? 'Destino' : 'Seleção original'}
          </dt>
          <dd>
            {destination}
            {account &&
              (session.execution.readError || session.execution.status?.liveError || session.execution.liveStale
                ? ' · estado da conta desatualizado'
                : liveAuthorized
                  ? ' · live autorizado'
                  : account.connected
                    ? ' · conectada'
                    : ' · desconectada')}
          </dd>
        </div>
        <div>
          <dt>Pedido</dt>
          <dd>{submission.requestId}</dd>
        </div>
        {!mss && record?.positionSizing === 'margin_per_slot' && <div>
          <dt>{record.marginPerSlotUsdt ? 'Margem por posição solicitada' : 'Dimensionamento live'}</dt>
          <dd>{record.marginPerSlotUsdt ? <RequestedMargin record={record} /> : 'Margem por vaga × alavancagem do contrato'}</dd>
        </div>}
        {!mss && record?.useVenueLeverage && <div>
          <dt>Alavancagem live</dt>
          <dd>{target?.venue === 'bybit' ? 'Vigente na Bybit por contrato' : 'Vigente na BingX por lado e contrato'}, limitada pelo teto autorizado</dd>
        </div>}
        {record?.bingxEntryMode && <div>
          <dt>Entrada na BingX</dt>
          <dd>{({ market: 'A mercado', limit_gtc: 'Limite GTC', fok: 'Limite FOK', passive_gtc_chase: 'GTC passiva com Chase' })[record.bingxEntryMode]}</dd>
        </div>}
        {record?.bingxExitMode === 'gtc_chase' && <div>
          <dt>Saída na BingX</dt>
          <dd>Stop a mercado · alvo 3R com GTC e Chase contínuo</dd>
        </div>}
        {leverage && target && target.venue !== 'paper' && <div>
          <dt>{leverageLabel(record?.exactLeverage || exactLeverage)}</dt>
          <dd>{leverage}×</dd>
        </div>}
        {target?.venue === 'bybit' && record?.bybitEntrySpreadCapBps != null && <div>
          <dt>Spread de entrada solicitado na Bybit</dt>
          <dd>≤ {record.bybitEntrySpreadCapBps} bps</dd>
        </div>}
        {!mss && target?.venue === 'bingx' && record?.bingxEntrySpreadCapBps != null && <div>
          <dt>Spread de entrada solicitado na BingX</dt>
          <dd>≤ {record.bingxEntrySpreadCapBps} bps</dd>
        </div>}
        {!study && receipt && (
          <div>
            <dt>Controlador</dt>
            <dd>rev {receipt.revision} · aceito</dd>
          </div>
        )}
        {!study && receipt && (
          <div>
            <dt>Campanha</dt>
            <dd>{campaign || 'Aguardando identificação pelo Factory'}</dd>
          </div>
        )}
        {!studySummary && record?.periodEnd && (
          <div>
            <dt>Fim exclusivo</dt>
            <dd>{record.periodEnd} UTC</dd>
          </div>
        )}
        {showPaperWallet && (
          <div>
            <dt>Carteira paper</dt>
            <dd>
              {walletId ?? paper?.walletId ?? '—'} · capital inicial{' '}
              {wallets?.wallets.find((w) => w.id === walletId)
                ?.initialCapitalUsdt ??
                (walletId && walletId !== paper?.walletId
                  ? '—'
                  : (paper?.initialCapital ?? '—'))}{' '}
              USDT
            </dd>
          </div>
        )}
        {mssPaperWalletId && <div>
          <dt>Dimensionamento paper</dt>
          <dd>Até cinco posições a 1× · até 1/5 do patrimônio elegível por vaga, limitado pela margem livre</dd>
        </div>}
        {showPaperWallet && paper?.heartbeatAt && (!walletId || walletId === paper.walletId) && (
          <div>
            <dt>Heartbeat paper</dt>
            <dd>
              {paper.heartbeatAt} · {paper.stale ? 'atrasado' : 'recente'}
            </dd>
          </div>
        )}
      </dl>
      {!study && profile?.whatIf && campaign && receipt?.whatIf &&
        <WhatIfReport key={campaign} campaign={campaign} sourceHash={receipt.whatIf.sourceHash}/>}
      {!study && profile?.mining && campaign && <MiningReport key={campaign} campaign={campaign} />}
      {studySummary && <OmexStudyResult summary={studySummary} requestId={submission.requestId} />}
      <StockStudies studies={record?.stockStudies} />
      {record && <ResearchProfileDetails record={record} />}
      {record && <MssBingxTerms record={record} />}
    </section>
  )
}
