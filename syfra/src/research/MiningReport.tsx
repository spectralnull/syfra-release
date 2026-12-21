import { useEffect, useState } from 'react'

type Row = Record<string, unknown>
const obj = (v: unknown): Row => v && typeof v === 'object' && !Array.isArray(v) ? v as Row : {}
const rows = (v: unknown) => Array.isArray(v) ? v.map(obj) : []
const text = (v: unknown) => typeof v === 'string' || typeof v === 'number' ? String(v) : '—'
const metric = (v: unknown) => Number.isFinite(Number(text(v))) ? (+text(v)).toFixed(2) : '—'
const params = (v: unknown) => Object.entries(obj(v)).map(([k, value]) => k + ' = ' + text(value)).join(', ') || 'Configuração fixa'
const labels: Record<string, string> = {
  no_closed_trades: 'Sem operações fechadas',
  training_sample: 'Amostra de treino insuficiente', validation_sample: 'Poucas operações na validação',
  positive_windows: 'Janelas positivas insuficientes', mc_drawdown: 'DD simulado acima do limite',
  no_evaluable_candidates: 'Nenhuma configuração avaliável', insufficient_occ_listing_history: 'Histórico curto',
  stress_fees: 'Taxas', stress_slippage: 'Slippage', stress_delay: 'Atraso',
}
const reason = (v: unknown) => text(v).startsWith('inconclusive_funding') ? 'Funding inconclusivo' : labels[text(v)] ?? text(v)
const reasons = (v: unknown) => Array.isArray(v) && v.length ? v.map(reason).join(' · ') : '—'

export function isMiningSummary(v: unknown) {
  const r = obj(v)
  return obj(r.plan).version === 'parametric@1' && /^[a-f0-9]{64}$/.test(text(r.planHash)) &&
    Array.isArray(r.contracts) && r.contracts.every(c => /^[A-Z0-9][A-Z0-9-]{0,51}USDT$/.test(text(obj(c).symbol))) &&
    ['planned', 'executed', 'selected', 'eligible', 'rejected'].every(k => Number.isSafeInteger(obj(r.totals)[k]))
}

export function MiningOverview({ data, imported = false }: { data: unknown, imported?: boolean }) {
  const summary = obj(data), t = obj(summary.totals), plan = obj(summary.plan)
  const unavailable = rows(summary.contracts).filter(r => !!r.reason)
  return <section className="mining-overview">
    <strong>{text(plan.mode)} · histórico reconciliado · Paper</strong>
    <p>{rows(summary.contracts).length} contratos processados · {text(t.executed)} / {text(t.planned)} candidatas
      {' · '}{text(t.unavailable)} candidatas indisponíveis</p>
    <p>{text(t.selected)} selecionadas · {text(t.rejected)} reprovadas no OOS · {text(t.eligible)} elegíveis Paper</p>
    <p>{text(t.stresses)} estresses · {text(t.simulations)} simulações com reinvestimento
      {' · '}{text(t.nativeSimulations)} simulações aditivas nativas</p>
    {Object.entries(obj(summary.current)).map(([s,n]) => <p key={s}>{s} · {text(n)} / {rows(plan.grid).length}</p>)}
    {!!unavailable.length && <details><summary>{unavailable.length} contratos indisponíveis</summary>
      {unavailable.map(r => <p key={text(r.symbol)}>{text(r.symbol)} · {reason(r.reason)}</p>)}</details>}
    <details><summary>Execução por etapa e plano confirmado</summary>
      <p>Contagens de resultados registrados, incluindo o reaproveitamento do cache. Zero indica ausência de evidência.</p>
      <p>Plano {text(summary.planHash)} · modelo {text(plan.model)}</p>
      {Object.entries(obj(plan.stages)).map(([k,v]) => <p key={k}>{k} · {v
        ? text(v) + ' · ' + text(obj(t.calls)[k]) + ' registros' : 'Fora do plano'}</p>)}
      <pre>{JSON.stringify(plan,null,2)}</pre>
    </details>
    {imported && rows(summary.contracts).map(r => <details key={text(r.symbol)}>
      <summary>{text(r.symbol)} · {r.reason ? reason(r.reason) : r.selected ? params(r.selected) : 'Sem seleção'}</summary>
      {r.detail ? <MiningDetail data={r.detail} /> : <pre>{JSON.stringify(r,null,2)}</pre>}
    </details>)}
  </section>
}

export function MiningDetail({ data }: { data: unknown }) {
  const detail = obj(data), lock = obj(detail.freeze)
  return <section className="mining-detail">
    {detail.unavailable != null && <p role="alert">{reason(detail.unavailable)}</p>}
    {detail.freeze != null && <p>{lock.parameters ? 'Seleção congelada · ' + params(lock.parameters) : 'Sem vencedora'}
      {' · '}{text(lock.hash)}</p>}
    {rows(detail.final).map((f,i) => <p key={i}>OOS · {params(f.parameters)} · {text(f.outcome)} · PF {metric(f.pf)}
      {' · '}DD {metric(f.drawdown)}% · {text(f.trades)} operações · {reasons(f.reasons)}</p>)}
    {!!rows(detail.periods).length && <div className="mining-scroll"><table>
      <caption>Validações internas · retornos líquidos e drawdown em %</caption>
      <thead><tr>{['Parâmetros','Mediana','Pior DD','Operações','DD p95','Motivos'].map(k => <th key={k}>{k}</th>)}</tr></thead>
      <tbody>{rows(detail.periods).map((p,i) => <tr key={i}>
        <td><details><summary>{params(p.parameters)}</summary>
          {rows(p.windows).map((w,j) => <div key={j}>Janela {j+1} · treino {metric(obj(w.train).returnPct)}% · validação
            {' '}{metric(obj(w.validation).returnPct)}% · taxas {metric(obj(w.validation).fees)} · slippage
            {' '}{metric(obj(w.validation).slippage)} · funding {metric(obj(w.validation).funding)} USDT</div>)}
          <pre>{JSON.stringify(p,null,2)}</pre>
        </details></td>
        <td>{metric(p.medianPct)}</td><td>{metric(p.worstDrawdownPct)}</td><td>{text(p.trades)}</td>
        <td>{metric(obj(obj(p.mc).drawdownPct)['95'])}</td><td>{reasons(p.reasons)}</td>
      </tr>)}</tbody></table></div>}
    <details><summary>Evidências do contrato e custos</summary><pre>{JSON.stringify(detail,null,2)}</pre></details>
  </section>
}

export function MiningReport({ campaign }: { campaign: string }) {
  const [open,setOpen] = useState(false)
  const [summary,setSummary] = useState<Row>()
  const [symbol,setSymbol] = useState('')
  const [detail,setDetail] = useState<Row>()
  const [error,setError] = useState('')
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    let timer: number
    const fetchJson = async (q: URLSearchParams) => {
      const response = await fetch('/api/strategies/mining?' + q, { signal: controller.signal,
        headers: { 'X-Syfra-Campaign-Scope': 'paper' }, cache: 'no-store' })
      if (!response.ok) throw Error()
      return obj(await response.json())
    }
    async function update() {
      try {
        const info = await fetchJson(new URLSearchParams({ campaign }))
        if (!isMiningSummary(info) || obj(info.plan).campaign !== campaign) throw Error()
        setSummary(info)
        if (symbol) {
          const next = await fetchJson(new URLSearchParams({ campaign,symbol }))
          if (next.planHash !== info.planHash || next.symbol !== symbol) throw Error()
          setDetail(next)
        }
        setError('')
        if (text(info.status).startsWith('completed')) return
      } catch {
        if (controller.signal.aborted) return
        setDetail(undefined)
        setError('Aguardando evidências válidas do Factory.')
      }
      if (!controller.signal.aborted) timer = window.setTimeout(update,8000)
    }
    void update()
    return () => { controller.abort(); window.clearTimeout(timer) }
  },[campaign,open,symbol])
  return <details className="mining-report" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>Mineração e evidências por contrato</summary>
    {summary && <><MiningOverview data={summary} />
      <label>Contrato <select value={symbol} onChange={e => { setDetail(undefined); setSymbol(e.target.value) }}>
        <option value="">Selecione…</option>
        {rows(summary.contracts).map(r => <option key={text(r.symbol)} value={text(r.symbol)}>
          {text(r.symbol)} · {r.reason ? reason(r.reason) : r.eligible ? 'Paper' : r.rejected ? 'Reprovada' : r.selected ? 'Selecionada' : 'Sem seleção'}
        </option>)}
      </select></label></>}
    {error && <p role="status">{error}</p>}
    {detail && <MiningDetail data={detail} />}
  </details>
}
