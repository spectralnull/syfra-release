import { proofReason, readWhatIf, WhatIfOverview } from '../research/WhatIfReport'
import { isMiningSummary, MiningOverview } from '../research/MiningReport'
import { Opportunities } from './Opportunities'
import { Discovery } from './Discovery'
import { useId, useRef, useState } from 'react'
import './evidence.css'

type Row = Record<string, unknown>
const object = (v: unknown): v is Row => !!v && typeof v === 'object' && !Array.isArray(v)
const text = (value: unknown) => typeof value === 'string' || typeof value === 'number' ? String(value) : ''
const hash = (value: unknown) => /^[a-f0-9]{64}$/.test(text(value))
const list = (value: unknown) => Array.isArray(value) ? value.map(text).filter(Boolean).join(' · ') : ''
const statuses = ['pass', 'pending', 'fail']
const origins: Record<string, string> = {
  synthetic: 'Demonstração sintética',
  snapshot: 'Revisões fornecidas',
  development: 'Desenvolvimento',
}

export function readEvidence(raw: string) {
  const report: unknown = JSON.parse(raw)
  if (object(report) && report.authorization === 'none' && (report.schema === 'alg.v1' ||
      (report.schema === 1 && report.scope === 'isolated' && report.history === 'retrospective'))) {
    const saved = report.schema === 'alg.v1'
    const source = saved ? report.preview : report
    const job = saved ? report.job : report
    if (!object(source) || !object(job) || !object(job.report) || !Array.isArray(job.report.approval) ||
        !hash(source.revision) || !hash(saved ? source.sha256 : source.source) ||
        !object(source.policy) || source.policy.authorization !== 'none' || source.policy.venue !== 'paper' ||
        !Array.isArray(source.members) || source.members.length > 512 || !source.members.length ||
        typeof source.end !== 'number' || !Number.isFinite(new Date(source.end).getTime())) throw Error()
    if (saved && (!object(job.period) || job.period.revision !== source.revision ||
        job.recordId !== source.recordId || job.bankId !== source.bankId)) throw Error()
    const receipt = job.report
    const rows = saved ? job.results : source.members
    if (!Array.isArray(rows) || rows.length > 512 || !rows.every(object)) throw Error()
    const cases: string[] = []
    for (const [name, book] of [['Paper', receipt.paper], ['Shadow', receipt.shadow]] as const) {
      if (object(book)) cases.push([name, text(book.capital)+' USDT', text(book.members)+' setups admitidos',
        text(book.admitted)+' entradas', 'patrimônio '+text(book.equity), 'DD '+text(book.ddPct)+'%'].join(' · '))
    }
    for (const row of rows) {
      const member = source.members.find((m:unknown) => object(m) && m.key === row.key)
      if (!object(member)) throw Error()
      cases.push([text(member.symbol), text(member.interval), text(member.name), row.parity === true ? 'paridade' :
        (text(row.error) || 'sem paridade'), 'aquecimento '+text(row.warmup)+'/'+text(row.required)].join(' · '))
    }
    const data:Row = {action:'Carteira .alg · histórico · '+source.members.length+' setups', cases,
      limitation:'Recibo local de simulação. Confira a revisão no Databank antes de usar a evidência.'}
    return {kind:'Carteira .alg · corte UTC', key:text(source.revision), timestamp:new Date(source.end).toISOString(),
      verdict:{technical:'pending', quantitative:'pending', operational:'unverified', economic:'insufficient', authorization:'none'} as Row,
      revisions:[], changes:[], gaps:job.report.approval.map(text), skipped:[],
      checks:[{name:'alg-portfolio',version:'1',status:'pending',reason:'',data,subjects:['databank'],events:[] as Row[],alerts:[] as Row[]}]}
  }
  if (object(report) && report.schema === 'health.v1' && report.authorization === 'none' &&
      object(report.risk) && hash(report.risk.revision) && Array.isArray(report.items) && Array.isArray(report.events) &&
      Array.isArray(report.signals) && report.events.length<=500 && report.signals.length<=500 &&
      typeof report.risk.at==='number' && Number.isFinite(new Date(report.risk.at).getTime())) {
    const risk=report.risk
    const key=text(risk.revision)
    const events=report.events.filter(object)
    const study=object(report.prospective)?report.prospective:{}
    const coverage=object(study.coverage)?study.coverage:{}
    const service=object(study.service)?study.service:{}
    const summary=study.mode==='prospective' ? ['Observe · '+text(service.state)+' · heartbeat '+text(service.heartbeat)+' · atraso ms '+text(service.lag),
      'Recibos '+text(coverage.received)+' / '+text(coverage.expected)+' · faltantes '+text(coverage.missing)+' · livros recuperados '+text(coverage.recovered)+' · profundidade '+text(coverage.depth)+' · saídas '+text(coverage.exitsCovered)+' / '+text(coverage.exitsExpected),
      'T0 '+(text(study.since)||'N/A')+' · comparados '+text(study.matched)+' / '+text(study.signals)+' · '+text(study.issue)] : []
    const data:Row={action:'Strategy Health · '+text(risk.campaign)+' · '+text(risk.mode)+' · v'+text(risk.version),
      limitation:'Snapshot do executor. Sem validação econômica ou permissão de negociação.',
      cases:summary.concat(events.map(e=>text(e.strategy)+' · '+text(e.state)+' · v'+text(e.version)+' · '+list(e.reasons)))}
    return {kind:'Strategy Health · relatório local', key, timestamp:new Date(Number(risk.at)).toISOString(),
      verdict:{technical:'pending', quantitative:'pending', operational:'unverified', economic:'insufficient', authorization:'none'} as Row,
      revisions:[], changes:[], gaps:[], skipped:[], checks:[{name:'strategy-health',version:'1',status:'pending',reason:'',
        data,subjects:['strategy-monitor'],events:[] as Row[],alerts:[] as Row[]}]}
  }
  if (!object(report) || report.schema !== 1 || !hash(report.resultHash) ||
      !object(report.plan) || !object(report.verdict) || report.verdict.authorization !== 'none' ||
      !Array.isArray(report.results) || report.results.length > 500) throw Error()
  const { verdict, plan } = report
  const kind = text(plan.kind)
  if (!Object.hasOwn(origins, kind) || !object(plan.base) || !object(plan.candidate) ||
      !object(plan.impact) || !object(plan.files) || !object(plan.sources) || !Array.isArray(plan.tasks) ||
      !Array.isArray(plan.issues) || !['technical', 'quantitative', 'operational', 'economic'].every(k =>
        typeof verdict[k] === 'string')) throw Error()
  const checks = report.results.map((r: unknown) => {
    if (!object(r) || !statuses.includes(text(r.status)) || typeof r.check !== 'string' ||
        !Number.isSafeInteger(r.version) || !object(r.subjects)) throw Error()
    const data = object(r.data) ? r.data : {}
    const events: Row[] = Array.isArray(data.trace) ? data.trace.filter(object) : []
    const alerts: Row[] = Array.isArray(data.findings) ? data.findings.filter(object) : []
    return { name: r.check, version: text(r.version), status: text(r.status), reason: text(r.reason),
      subjects: Object.keys(r.subjects), data, events, alerts }
  })
  const { base, candidate, sources, impact, files } = plan
  const revisions = Object.keys(impact).map(name => {
    const a = base[name], b = candidate[name]
    return { name, before: object(a) ? text(a.effective) : text(plan.reference),
      after: object(b) ? text(b.effective) : text(sources[name]), reason: list(impact[name]) }
  })
  const changes = Object.entries(files).map(([path, entry]) => ({
    path, before: object(entry) ? text(entry.base) : '', after: object(entry) ? text(entry.candidate) : '',
  }))
  return { kind: origins[kind], verdict, checks, revisions, changes, key: text(report.resultHash),
    timestamp: text(report.timestamp), gaps: [list(plan.issues), list(plan.quantitativeGaps)].filter(Boolean),
    skipped: plan.tasks.filter(object).filter(t => t.action === 'skip').map(t => text(t.check) + ' · ' + text(t.reason)) }
}

type Evidence = ReturnType<typeof readEvidence>

function decision(data: unknown) {
  if (!object(data)) return '—'
  const summary = ['status', 'outcome', 'strategy', 'netPnlUsdt', 'feesUsdt', 'observedFundingUsdt',
    'net', 'accepted', 'count', 'cut', 'vintage'].filter(k => ['string', 'number', 'boolean'].includes(typeof data[k]))
  return summary.map(k => k + ' ' + String(data[k])).join(' · ') || '—'
}

function EventInputs({ event }: { event: Row }) {
  const fields = ['at', 'known', 'settled', 'eligible', 'score', 'cost', 'net', 'equity',
    'receipt', 'observations', 'configHash', 'end']
  const inputs = Object.fromEntries(fields.filter(k => Object.hasOwn(event, k)).map(k => [k, event[k]]))
  return <details>
    <summary>Entradas e resultados completos</summary>
    <pre>{JSON.stringify({ ...inputs, base: event.base, candidate: event.candidate }, null, 2)}</pre>
  </details>
}

export function EvidenceSummary({ report }: { report: Evidence }) {
  const [component, select] = useState('')
  const { verdict, checks, revisions } = report
  const shown = checks.filter(r => !component || r.subjects.includes(component))
  const dimensions = [['Técnica', 'technical'], ['Decisões', 'quantitative'], ['Economia', 'economic'],
    ['Operação', 'operational']]
  return (
    <>
      <p className="ev-origin">{report.kind} · {report.timestamp}</p>
      <div className="ev-verdict">
        {dimensions.map(([label, key]) => <div key={key}>
          <span>{label}</span><b data-status={text(verdict[key])}>{text(verdict[key])}</b>
        </div>)}
      </div>
      <p>{text(verdict.economicReason)}</p>
      {report.gaps.map((g, i) => <p role="alert" key={i}>{g}</p>)}
      <label>Componente{' '}
        <select value={component} onChange={e => select(e.currentTarget.value)}>
          <option value="">Todos</option>
          {revisions.map(r => <option key={r.name}>{r.name}</option>)}
        </select>
      </label>
      <details>
        <summary>Referência → candidata</summary>
        {revisions.filter(r => !component || component === r.name).map(r => (
          <div key={r.name}><b>{r.name}</b><p>{r.reason}</p><code>{r.before || '—'} → {r.after || '—'}</code></div>
        ))}
        {report.changes.map(c => <p key={c.path}>{c.path}<br /><code>{c.before || '—'} → {c.after || '—'}</code></p>)}
      </details>
      {shown.map(({ name, version, data, events, alerts, status, reason }) => {
        const unit = object(data.protocol) ? text(data.protocol.unit) : ''
        return <details key={name} open={name === 'opportunity-paths' || name === 'family-discovery' || status === 'fail' || !!data.firstDifference || !!alerts.length || !!data.outcome}>
          <summary><b data-status={status}>{status}</b> · {name} v{version} {text(data.outcome)}</summary>
          {(reason || text(data.reason)) && <p>{reason || text(data.reason)}</p>}
          {text(data.producer) && <p>{text(data.producer)}</p>}
          {name === 'whatif-history' && Array.isArray(data.books) && <>
            <p>{data.books.length} livros · {text(data.trades)} operações fechadas em simulações históricas</p>
            {data.books.filter(object).map((book,i) => <details key={i}>
              <summary>{text(book.symbol)} · janela {text(book.window)} · {text(book.exit)} · {text(book.trades)} operações</summary>
              {Array.isArray(book.tests) && book.tests.filter(object).map((t,j) =>
                <p key={j}>{text(t.executor)} · {object(t.rule) && t.rule.removePct != null ?
                  text(t.rule.removePct) + '%' : 'N = ' + text(t.requested)} · {text(t.removed)} removidas · PF líquido {text(t.profitFactor)}
                  {' · '}{text(t.status)} {proofReason(t.reason)}</p>)}
            </details>)}
          </>}
          {name === 'whatif-parity' && Array.isArray(data.comparisons) && <>
            <p>WhatIf · {text(data.trades)} operações sintéticas · mesmo livro líquido</p>
            {data.comparisons.filter(object).map((r,i) => <p key={i}>{text(r.percent)}% · {text(r.removed)} removidas ·
              AlgoMaker PF {text(r.nativePF)} · {text(r.nativeNet)} USDT · Factory PF {text(r.factoryPF)} · {text(r.factoryNet)} USDT</p>)}
          </>}
          {name === 'family-discovery' && status === 'pass' && <Discovery study={data.study} />}
          {name === 'opportunity-paths' && status === 'pass' && <Opportunities study={data.study} />}
          {typeof data.count === 'number' && <p>{data.count} testes · {list(data.tests)}</p>}
          {Array.isArray(data.cases) && data.cases.length > 0 && <details>
            <summary>Testes e arquivos aprovados</summary>
            {data.cases.map((test, i) => <p key={i}><code>{text(test)}</code></p>)}
          </details>}
          {list(data.failures) && <p role="alert">{list(data.failures)}</p>}
          {typeof data.difference === 'number' && <p>Efeito médio {data.difference.toFixed(6)} {unit}
            {Array.isArray(data.interval95) && <> · IC 95% [{list(data.interval95)}]</>}</p>}
          {typeof data.covered === 'number' && <p>Cobertura {data.covered} / {text(data.intervals)}</p>}
          {object(data.review) && <p>{text(data.review.owner)} · próxima revisão em {text(data.nextReview)}</p>}
          {Array.isArray(data.alerts) && data.alerts.filter(object).map((a, i) =>
            <p role="alert" key={i}>Alerta · {text(a.at)} · {text(a.layer)} · {text(a.consecutive)} avaliações seguidas</p>)}
          {alerts.map((a, i) => <p key={i}>{text(a.at)} · {list(a.layers)}</p>)}
          {text(data.action) && <p>{text(data.action)}</p>}
          {text(data.limitation) && <p>{text(data.limitation)}</p>}
          {events.map((event, i) => {
            const id = (object(event.receipt) && text(event.receipt.entry_receipt_id)) ||
              text(event.id) || text(event.component) || String(i + 1)
            const first = id === data.firstDifference
            return <details key={i} open={first}>
              <summary>{first && 'Primeira divergência · '}{id}</summary>
              <p>Referência · {decision(event.base)}</p>
              <p>Candidata · {decision(event.candidate)}</p>
              <EventInputs event={event} />
            </details>
          })}
        </details>
      })}
      <details><summary>Dispensas · {report.skipped.length}</summary>
        {report.skipped.map((v, i) => <p key={i}>{v}</p>)}
      </details>
      <p>Hash de reprodução</p><code>{report.key}</code>
    </>
  )
}

export function EvidenceReader() {
  const ref = useRef<HTMLDialogElement>(null)
  const generation = useRef(0)
  const [whatIf, setWhatIf] = useState<ReturnType<typeof readWhatIf>>()
  const [mining, setMining] = useState<Row>()
  const [report, setReport] = useState<Evidence>()
  const [error, setError] = useState(false)
  const title = useId()
  async function load(file: File) {
    const version = ++generation.current
    setReport(undefined)
    setMining(undefined)
    setWhatIf(undefined)
    setError(false)
    try {
      if (file.size > 2_000_000 || !file.name.endsWith('.json')) throw Error()
      const raw = await file.text()
      const imported = JSON.parse(raw)
      const summary = imported?.results?.mining
      const proofs = readWhatIf(imported)
      const hasMining = isMiningSummary(summary) && summary.plan.campaign === imported.campaignId
      if (proofs || hasMining) {
        if (version === generation.current) {
          if (hasMining) setMining(summary)
          setWhatIf(proofs)
        }
        return
      }
      const parsed = readEvidence(raw)
      if (version === generation.current) setReport(parsed)
    } catch {
      if (version === generation.current) setError(true)
    }
  }
  return <>
    <button type="button" className="ev-trigger" onClick={() => ref.current?.showModal()}>Evidências</button>
    <dialog className="ev-dialog" ref={ref} aria-labelledby={title} onClose={() => {
      generation.current++
      setReport(undefined)
      setMining(undefined)
      setWhatIf(undefined)
      setError(false)
    }}>
      <header><strong id={title}>Evidências de validação</strong>
        <button type="button" onClick={() => ref.current?.close()}>Fechar</button>
      </header>
      <div className="ev-content">
        <p>Arquivo local com origem declarada pelo autor. Sem autorização financeira.</p>
        <label>Abrir relatório JSON
          <input type="file" accept=".json" onChange={e => {
            const file = e.target.files?.[0]
            e.target.value = ''
            if (file) void load(file)
          }} />
        </label>
        {error && <p role="alert">Use um relatório de validação v1 ou uma exportação de carteira .alg, mineração ou WhatIf de até 2 MB.</p>}
        {whatIf && <WhatIfOverview {...whatIf}/>}
        {mining && <MiningOverview data={mining} imported />}
        {report && <EvidenceSummary key={report.key} report={report} />}
      </div>
    </dialog>
  </>
}
