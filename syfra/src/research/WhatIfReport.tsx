import { useEffect, useState } from 'react'
import { validWhatIfRule, type WhatIfRule } from './contract'
import { campaignFetch, useCampaignScope } from './campaignScope'

const statuses = { PASS: 'Atingiu o mínimo', FAIL: 'Abaixo do mínimo', INFO: 'Informativa', UNAVAILABLE: 'Indisponível' }
const reasons: Record<string,string> = {
  no_closed_trades: 'Sem operações fechadas', insufficient_trades: 'Operações insuficientes',
  no_losses: 'Sem perdas para calcular o PF', empty_remainder: 'Nenhuma operação restante',
  incomplete_ledger: 'Livro incompleto',
}
export const proofReason = (reason: unknown) => typeof reason === 'string' ? reasons[reason] ?? reason : ''
type Row = Record<string, unknown>
type Summary = {
  campaign: string; sourceHash: string; status?: string; destinationReplay?: unknown
  tests: ({ rule: WhatIfRule; executor: string } & Record<keyof typeof statuses, number>)[]
  contracts: { symbol: string; evaluated: number }[]
}
const object = (v: unknown): v is Row => !!v && typeof v === 'object' && !Array.isArray(v)
const text = (v: unknown) => typeof v === 'string' || typeof v === 'number' ? String(v) : '—'
const count = (v: unknown) => Number.isSafeInteger(v) && Number(v) >= 0
const hash = (v: unknown) => /^[0-9a-f]{64}$/.test(text(v))
const symbolPattern = /^[A-Z0-9][A-Z0-9-]{0,51}USDT$/

function ReplayEvidence({data,symbol}: {data: Row; symbol: string}) {
  const p = data.portfolio
  const members = Array.isArray(data.members) ? data.members.filter(object).filter(m => m.symbol === symbol) : []
  const verified = data.status === 'verified' && object(p) && hash(data.evidenceHash)
  return <section aria-label="Replay de execução BingX">
    <strong>Carteira BingX simulada · {verified ? 'validada' : 'Live bloqueado'}</strong>
    <p>Alavancagem atual aplicada ao histórico · {text(data.individualPass)} aprovações individuais na Bybit</p>
    {object(p) && <p>Carteira · {text(p.trades)} operações · líquido {text(p.net)} USDT · PF {text(p.profitFactor)}
      {' · '}DD {text(p.maxDrawdownPct)}% · pico de {text(p.peakSlots)} vagas</p>}
    {!verified && <p role="status">{data.status === 'pending' ? 'Aguardando a seleção individual.' :
      'Replay inconclusivo. Confira a cobertura de mercado, alavancagem e liquidação.'}</p>}
    {Array.isArray(data.gaps) && data.gaps.length > 0 && <p>{data.gaps.map(text).join(' · ')}</p>}
    {members.map(m => <details key={text(m.strategy)}>
      <summary>{text(m.strategy)} · execuções simuladas na BingX</summary>
      <p>{text(m.trades)} operações · diferença para a Bybit {text(m.tradeCountDelta)} · líquido {text(m.net)} USDT
        {' · '}PF {text(m.profitFactor)} · DD {text(m.maxDrawdownPct)}%</p>
      {object(m.refusals) && Object.entries(m.refusals).map(([reason,n]) =>
        <p key={reason}>{reason} · {text(n)}</p>)}
      {Array.isArray(m.whatIf) && m.whatIf.filter(object).map((test,i) =>
        <p key={i}>WhatIf {i+1} · {text(test.status)} · PF {text(test.profitFactor)}</p>)}
    </details>)}
  </section>
}

export function formatProof(rule: WhatIfRule) {
  const remove = rule.removeCount == null ? rule.removePct + '% (para cima)' : 'exatamente ' + rule.removeCount
  const threshold = rule.minProfitFactor == null ? 'sem mínimo' :
    'PF ' + (rule.comparison === 'gt' ? '> ' : '≥ ') + rule.minProfitFactor
  return 'Remover ' + remove + ' dos melhores trades · ' +
    (rule.mode === 'eliminatory' ? 'eliminatória' : 'informativa') + ' · ' + threshold
}

export function isWhatIfSummary(data: unknown, campaign: unknown): data is Summary {
  return object(data) && typeof campaign === 'string' && data.campaign === campaign &&
    data.version === 'whatif@1' && hash(data.sourceHash) && Array.isArray(data.contracts) &&
    data.contracts.every(r => object(r) && symbolPattern.test(text(r.symbol)) && count(r.evaluated)) &&
    Array.isArray(data.tests) && data.tests.length > 0 && data.tests.length <= 32 &&
    data.tests.every(t => object(t) && t.executor === 'Factory.closed_net' && validWhatIfRule(t.rule as WhatIfRule)
      && Object.keys(statuses).every(key => count(t[key])))
}

function validStrategies(data: unknown, summary: Summary, symbol?: string): data is Row[] {
  return Array.isArray(data) && data.every(s => object(s) && (!symbol || s.symbol === symbol) &&
    summary.contracts.some(c => c.symbol === s.symbol) && object(s.whatIf) && s.whatIf.version === 'whatif@1' &&
    s.whatIf.sourceHash === summary.sourceHash && hash(s.whatIf.inputHash) && hash(s.whatIf.resultHash) &&
    ['final_oos','pooled_validation'].includes(text(s.whatIf.scope)) && count(s.whatIf.trades) &&
    Array.isArray(s.whatIf.tests) && s.whatIf.tests.length === summary.tests.length &&
    s.whatIf.tests.every((t: unknown,i: number) => object(t) && t.executor === summary.tests[i].executor &&
      t.version === 'whatif@1' && Object.hasOwn(statuses,text(t.status)) && validWhatIfRule(t.rule as WhatIfRule) &&
      formatProof(t.rule as WhatIfRule) === formatProof(summary.tests[i].rule) &&
      (t.status === 'UNAVAILABLE' ? t.profitFactor === null :
        count(t.removed) && count(t.remaining) && typeof t.profitFactor === 'string' &&
        t.profitFactor.trim() !== '' && Number.isFinite(Number(t.profitFactor)))))
}

export function readWhatIf(data: unknown) {
  if (!object(data) || !object(data.results) || data.results.whatIf == null) return
  const summary = data.results.whatIf
  const strategies = data.results.whatIfStrategies ?? data.results.approvedStrategies ?? []
  if (!isWhatIfSummary(summary,data.campaignId) || !validStrategies(strategies,summary)) throw Error()
  const withReplay: Summary = { ...summary, destinationReplay:data.results.destinationReplay ?? summary.destinationReplay }
  return { summary:withReplay, strategies, approvedOnly: data.results.whatIfStrategies == null }
}

export function WhatIfOverview({ summary, strategies, approvedOnly }: {
  summary: Summary; strategies: Row[]; approvedOnly?: boolean
}) {
  return <section className="mining-overview">
    {object(summary.destinationReplay) && <ReplayEvidence data={summary.destinationReplay} symbol={text(strategies[0]?.symbol)}/>}
    <strong>WhatIf · operações fechadas · {summary.contracts.length} contratos processados</strong>
    <p>Cada prova parte do livro líquido original. As informativas preservam a decisão de aprovação.</p>
    {summary.tests.map((t,i) => <p key={i}>{formatProof(t.rule)} · {t.executor} · whatif@1<br/>
      {t.PASS} atingiram o mínimo · {t.FAIL} abaixo · {t.INFO} sem limite · {t.UNAVAILABLE} indisponíveis</p>)}
    {approvedOnly && <p>Detalhes das estratégias aprovadas incluídas na exportação.</p>}
    {strategies.map((s,j) => {
      const report = s.whatIf as Row
      return <details key={j} open={strategies.length === 1}>
        <summary>{text(s.symbol)} · {text(s.strategyId)} · {report.scope === 'pooled_validation' ?
          'Validações agrupadas' : 'OOS · PF original ' + text(s.netProfitFactor)} · {text(report.trades)} operações
          {s.outcome ? ' · ' + text(s.outcome) : ''}</summary>
        {(report.tests as Row[]).map((t,i) => <p key={i}>
          {formatProof(summary.tests[i].rule)} · {text(t.executor)} · {text(t.version)}<br/>
          {text(t.removed)} removidas · {text(t.remaining)} restantes · líquido {text(t.net)} USDT<br/>
          <b>PF líquido {text(t.profitFactor)} · {statuses[t.status as keyof typeof statuses]}</b>
          {t.reason ? ' · ' + proofReason(t.reason) : ''}
        </p>)}
        <details><summary>Valores exatos e assinaturas</summary><pre>{JSON.stringify(report,null,2)}</pre></details>
      </details>
    })}
  </section>
}

export function WhatIfReport({ campaign, sourceHash }: { campaign: string; sourceHash: string }) {
  const scope = useCampaignScope()
  const [open,setOpen] = useState(false)
  const [symbol,setSymbol] = useState('')
  const [result,setResult] = useState<ReturnType<typeof readWhatIf>>()
  const [error,setError] = useState(false)
  useEffect(() => {
    setResult(undefined)
    setError(false)
    if (!open) return
    const controller = new AbortController()
    let timer: number
    async function fetchProof(contract?: string) {
      const q = new URLSearchParams({ campaign, whatIf:'1' })
      if (contract) q.set('symbol',contract)
      const response = await campaignFetch(scope,'/api/strategies/mining?' + q,
        { signal:controller.signal,cache:'no-store' })
      if (!response.ok) throw Error()
      return response.json()
    }
    async function refresh() {
      try {
        const summary = await fetchProof()
        if (!isWhatIfSummary(summary,campaign) || summary.sourceHash !== sourceHash) throw Error()
        const detail = symbol ? await fetchProof(symbol) : { campaign,symbol,strategies:[] }
        if (detail.campaign !== campaign || detail.symbol !== symbol ||
            !validStrategies(detail.strategies,summary,symbol)) throw Error()
        if (controller.signal.aborted) return
        setResult({ summary,strategies:detail.strategies,approvedOnly:false })
        setError(false)
        if (summary.status?.startsWith('completed')) return
      } catch {
        if (controller.signal.aborted) return
        setResult(undefined)
        setError(true)
      }
      timer = window.setTimeout(refresh,8000)
    }
    void refresh()
    return () => { controller.abort(); window.clearTimeout(timer) }
  },[open,symbol,scope,campaign,sourceHash])
  function download() {
    if (!result) return
    const data = { campaignId:campaign, kind:'syfra.whatif', results:{
      whatIf:result.summary,whatIfStrategies:result.strategies } }
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([JSON.stringify(data)],{ type:'application/json' }))
    link.download = 'whatif-' + (symbol || 'resumo') + '.json'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href),1000)
  }
  return <details className="mining-report" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>WhatIf · resultados por contrato</summary>
    {error && <p role="status">Aguardando evidências válidas do Factory para esta campanha.</p>}
    {result && <>
      <label>Contrato <select value={symbol} onChange={e => setSymbol(e.target.value)}>
        <option value="">Resumo da campanha</option>
        {result.summary.contracts.map(r => <option key={r.symbol} value={r.symbol}>{r.symbol} · {r.evaluated} avaliadas</option>)}
      </select></label>
      <WhatIfOverview {...result}/>
      <button type="button" onClick={download}>Salvar JSON para Evidências</button>
    </>}
  </details>
}
