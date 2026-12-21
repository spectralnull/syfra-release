import { useEffect, useRef, useState } from 'react'
import { FiPlay } from 'react-icons/fi'
import { DatabankRequestError, readDatabankTest, startDatabankTest, type BacktestRange, type DatabankJob, type DatabankRecord } from './databankClient'

const day = 86_400_000
type TestRequest = { requestId: string; dates?: BacktestRange }
const statusLabels = { queued: 'Na fila', running: 'Em teste', completed: 'Concluído', partial: 'Parcial', failed: 'Falhou' }
const working = (job: DatabankJob) => job.status === 'queued' || job.status === 'running'
const number = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 4 })
const fmt = (n: number | null | undefined) => n != null && Number.isFinite(n) ? number.format(n) : '—'
const dateUtc = (ms?: number) => ms == null || !Number.isFinite(ms) ? '—' : new Date(ms).toISOString().slice(0, 10)
const message = (e: unknown) => e instanceof Error ? e.message : 'O resultado do Factory está indisponível.'

export function testDates(start: string, end: string): BacktestRange | undefined {
  if (!start && !end) return undefined
  const startMs = Date.parse(start + 'T00:00:00Z'), lastMs = Date.parse(end + 'T00:00:00Z')
  if (!Number.isFinite(startMs) || !Number.isFinite(lastMs) || startMs > lastMs)
    throw Error('Informe as duas datas UTC, com o fim igual ou posterior ao início.')
  return { startMs, endMs: lastMs + day }
}

export function DatabankTest({ bankId, record, disabled }: { bankId: string; record: DatabankRecord; disabled: boolean }) {
  const key = 'syfra.databank.test.v1.' + encodeURIComponent(bankId) + '.' + encodeURIComponent(record.id)
  const [saved, setSaved] = useState<TestRequest | null>(() => {
    try {
      const item = JSON.parse(sessionStorage.getItem(key) ?? 'null')
      return typeof item?.requestId === 'string' ? item : null
    } catch { return null }
  })
  const [start, setStart] = useState(saved?.dates ? dateUtc(saved.dates.startMs) : '')
  const [end, setEnd] = useState(saved?.dates ? dateUtc(saved.dates.endMs - 1) : '')
  const [job, setJob] = useState<DatabankJob | null>(null)
  const [error, setError] = useState('')
  const [sending, setSending] = useState(false)
  const [poll, setPoll] = useState(0)
  const submission = useRef<AbortController | null>(null)
  const terminal = !!job && job.requestId === saved?.requestId && !working(job)
  const watching = !!saved && !terminal
  useEffect(() => () => submission.current?.abort(), [])
  useEffect(() => {
    if (!saved || sending || terminal) return
    const controller = new AbortController()
    const requestId = saved.requestId
    let timer: ReturnType<typeof setTimeout>
    async function read() {
      try {
        const result = await readDatabankTest(requestId, controller.signal)
        if (controller.signal.aborted) return
        if (result.bankId !== bankId || result.recordId !== record.id) throw Error('Resultado pertence a outro registro.')
        setJob(result); setError('')
        if (working(result)) timer = setTimeout(read, 1500)
      } catch (e) { if (!controller.signal.aborted) setError(message(e)) }
    }
    void read()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [bankId, record.id, saved, sending, terminal, poll])

  async function run(retry: boolean) {
    if (submission.current) return
    let dates: BacktestRange | undefined
    try { dates = testDates(start, end) } catch (e) { setError(message(e)); return }
    const task = retry && saved ? saved : { requestId: crypto.randomUUID(), dates }
    const controller = new AbortController()
    submission.current = controller
    setSending(true); setError(''); setJob(null); setSaved(task)
    try { sessionStorage.setItem(key, JSON.stringify(task)) } catch { /* Current tab can still follow the test in memory. */ }
    try {
      const result = await startDatabankTest(bankId, record.id, task.requestId, task.dates, controller.signal)
      if (controller.signal.aborted) return
      if (result.bankId !== bankId || result.recordId !== record.id) throw Error('Resultado pertence a outro registro.')
      setJob(result)
    } catch (e) {
      if (!controller.signal.aborted) {
        setError(message(e))
        if (e instanceof DatabankRequestError && e.status >= 400 && e.status < 500) {
          setSaved(null)
          try { sessionStorage.removeItem(key) } catch { /* Optional tab storage. */ }
        }
      }
    }
    finally {
      submission.current = null
      if (!controller.signal.aborted) setSending(false)
    }
  }
  return <section className="databank-factory" aria-label="Backtest no Factory">
    <details className="databank-period">
      <summary>Período do teste · {start || end ? 'personalizado' : 'original de cada setup'}</summary>
      <div className="databank-dates">
        <label>De (UTC)<input type="date" value={start} disabled={sending || watching} onChange={e => setStart(e.target.value)} /></label>
        <label>Até (UTC)<input type="date" value={end} disabled={sending || watching} onChange={e => setEnd(e.target.value)} /></label>
        {(start || end) && <button type="button" className="worker-link" disabled={sending || watching}
          onClick={() => { setStart(''); setEnd('') }}>Usar período original</button>}
      </div>
    </details>
    <div className="research-editor-buttons">
      <button type="button" className="st-action st-action-accent" disabled={disabled || sending || watching}
        onClick={() => void run(false)}><FiPlay />Testar no Factory</button>
      <small>Backtest das regras originais. A operação pelo Monitor exige autorização própria.</small>
    </div>
    {watching && !job && !error && <p role="status">{sending ? 'Enviando teste…' : 'Consultando teste…'}</p>}
    {error && <p role="alert" className="research-notice">{error}{' '}
      {watching && <button type="button" className="worker-link" disabled={sending} onClick={() => { setError(''); setPoll(poll + 1) }}>Consultar novamente</button>}
      {watching && !job && <button type="button" className="worker-link" disabled={sending} onClick={() => void run(true)}>Retomar pedido</button>}
    </p>}
    {job && <DatabankResults key={job.requestId} job={job} />}
  </section>
}

export function DatabankResults({ job }: { job: DatabankJob }) {
  const [page, setPage] = useState(0)
  const size = 15
  const rows = job.results.slice(page * size, (page + 1) * size)
  return <div className="databank-results">
    <p role="status"><strong>{statusLabels[job.status]}</strong>{' · '}{job.processed}/{job.total} setups processados
      {!!job.partial && ' · ' + job.partial + ' parciais'}
      {job.failed > 0 && ' · ' + job.failed + ' com falha'}</p>
    {job.error && <p className="research-notice">{job.error}</p>}
    {job.results.length > 0 && <details>
      <summary>Resultados por estratégia ({job.results.length})</summary>
      {rows.map(row => <details key={row.id} className="databank-result">
        <summary><span>{row.name}</span> <small>{statusLabels[row.status]}</small></summary>
        <dl className="account-balance">
          <div><dt>Ativo / intervalo</dt><dd>{[row.symbol, row.interval].filter(Boolean).join(' · ') || '—'}</dd></div>
          {row.coverage?.partial && <div><dt>Período solicitado</dt><dd>{dateUtc(row.coverage.requestedStartMs)} – {dateUtc(row.coverage.requestedEndMs)} UTC</dd></div>}
          {row.coverage && <div><dt>Candles disponíveis</dt><dd>{fmt(row.coverage.bars)} · {dateUtc(row.coverage.firstMs)} – {dateUtc(row.coverage.lastMs)} UTC</dd></div>}
          {row.metrics && <>
            <div><dt>Trades / resultado líquido</dt><dd>{fmt(row.metrics.trades)} / {fmt(row.metrics.netProfit)}</dd></div>
            <div><dt>Profit factor / drawdown</dt><dd>{fmt(row.metrics.profitFactor)} / {fmt(row.metrics.drawdownPct)}%</dd></div>
          </>}
        </dl>
        {row.coverage?.partial && !row.error && <p className="research-notice">Cobertura parcial dos dados no período solicitado.</p>}
        {row.error && <p className="research-notice">{row.error}</p>}
        {!!row.monitorIssues?.length && <div className="databank-monitor-issues">
          <strong>Pendências no Monitor legado · use Criar campanha para avaliar a carteira .alg</strong>
          <ul>{row.monitorIssues.map(issue => <li key={issue}>{issue}</li>)}</ul>
        </div>}
      </details>)}
      {job.results.length > size && <div className="databank-pages">
        <button type="button" className="worker-link" disabled={page === 0} onClick={() => setPage(page - 1)}>Anterior</button>
        <span>{page * size + 1}–{page * size + rows.length} de {job.results.length}</span>
        <button type="button" className="worker-link" disabled={(page + 1) * size >= job.results.length} onClick={() => setPage(page + 1)}>Próxima</button>
      </div>}
    </details>}
  </div>
}
