import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { testDates } from './DatabankTest'

const api = '/api/strategies/research/databanks'
type Choice = { bankId: string; recordId: string; bank?: string; name?: string }
type Member = {
  key: string
  index: number
  name: string
  symbol: string
  interval: string
  origin: string
  quantity: number
  issues: string[]
  estimate?: unknown
  costs: { maker_fee: number; taker_fee: number; slippage_bps: number }
  execution: string
}
type Preview = Choice & {
  revision: string
  sha256: string
  name: string
  start: number
  end: number
  issues: string[]
  engine: string
  members: Member[]
  policy: {
    exclude: number[]
    workers: number
    capital: number
    reference: number
    sizing: string
    shadowCapital?: number
    maxAgeMs: number
    paperFeed?: 'local' | 'bybit-public'
    whatIf?: unknown
    minPF?: number
  }
}
type Wallet = {
  members: number
  admitted: number
  closed: number
  equity: string
  gross: string
  fees: string
  funding: string
  capital: number
  ddPct: string
  positions: Record<string, unknown>
  contracts: Record<string, unknown>
  rejected: Record<string, number>
  health: Record<string, unknown>
  first: Record<string, unknown>
  byMember: Record<string, number>
  coldExcluded: number
  whatIf?: unknown
  recent?: Array<{
    key: string
    kind: string
    at: number
    event: string
    side?: string
    price: string
    filled?: string
    fee?: string
    rejected?: string
    reason?: string
  }>
}
type Result = {
  key: string
  bars: number
  warmup: number
  required: number
  parity: boolean
  error?: string
  firstDifference: unknown
}
type Job = Choice & {
  status: string
  requestId: string
  error?: string
  period: { revision: string; paperRun?: string }
  processed: number
  total: number
  last?: string
  contract?: string
  results: Result[]
  awaiting?: number
  paper?: Wallet
  shadow?: Wallet
  feedError?: string
  management?: string
  report?: {
    paper?: Wallet
    shadow?: Wallet
    approval: string[]
    live: string
    native: unknown
    bingx?: { listed: number; status: string; members: Record<string, unknown> }
    replay?: { count: number; matched: number }
  }
}

export function isPortfolioText(text: string) {
  return /\bdatabank\b|\.alg\b|\brevis[aã]o\s*[:=]\s*[a-f0-9]{64}/i.test(text)
}

async function send<T>(data: unknown, path = '/portfolio', signal?: AbortSignal): Promise<T> {
  const response = await fetch(api + path, {
    cache: 'no-store',
    credentials: 'same-origin',
    signal,
    ...(data
      ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) }
      : {}),
  })
  const result = await response.json()
  if (!response.ok) throw Error(result.error ?? 'Operação indisponível.')
  return result
}

const date = (n: number) => new Date(n).toISOString().slice(0, 16).replace('T', ' ')
const fmt = (n: string | number) => Number(n).toLocaleString('pt-BR', { maximumFractionDigits: 5 })
function Evidence({ title, value }: { title: string; value: unknown }) {
  return value == null ? null : (
    <details>
      <summary>{title}</summary>
      <pre>{JSON.stringify(value, null, 2)}</pre>
    </details>
  )
}

function Summary({ book, title }: { book: Wallet; title: string }) {
  return (
    <div className="databank-result">
      <strong>
        {title} · {fmt(book.capital)} USDT
      </strong>
      <p>
        {book.members} setups admitidos · {book.admitted} entradas · {book.closed} saídas ·{' '}
        {Object.keys(book.positions).length} abertas
      </p>
      <p>
        Patrimônio {fmt(book.equity)} · Exposição bruta {fmt(book.gross)} · Taxas {fmt(book.fees)} · Funding{' '}
        {fmt(book.funding)} USDT · DD {fmt(book.ddPct)}%
      </p>
      {!!book.coldExcluded && <p>{book.coldExcluded} entradas durante o aquecimento ficaram de fora.</p>}
      {Object.keys(book.rejected).length > 0 && (
        <p role="status">
          Recusas ·{' '}
          {Object.entries(book.rejected)
            .map(([k, v]) => k + ' ' + v)
            .join(' · ')}
        </p>
      )}
      <Evidence title="Exposição por contrato e lado" value={book.contracts} />
      <Evidence title="Sinais e execuções simuladas recentes" value={book.recent} />
      <Evidence title="WhatIf" value={book.whatIf} />
    </div>
  )
}

const lastReceipt = 'syfra.alg.view'
function remember(id: string) {
  try {
    sessionStorage.setItem(lastReceipt, id)
  } catch {
    /* optional */
  }
}

/** Read-only historical receipt. Never merge research funds with the selected account. */
export function PortfolioReader({ panel }: { panel: string }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        type="button"
        className="ev-trigger"
        title="Consultar carteira .alg isolada"
        aria-label="Consultar carteira .alg isolada"
        onClick={() => setOpen(true)}
      >
        Consultar recibo .alg
      </button>
      {open && createPortal(<ReceiptDialog panel={panel} close={() => setOpen(false)} />, document.body)}
    </>
  )
}

function ReceiptDialog({ panel, close }: { panel: string; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [id, setId] = useState(() => {
    try {
      return sessionStorage.getItem(lastReceipt) ?? ''
    } catch {
      return ''
    }
  })
  const [source, setSource] = useState<{ job: Job; preview: Preview }>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    dialog.current?.showModal()
  }, [])
  async function read() {
    setError('')
    setSource(undefined)
    setBusy(true)
    try {
      if (!/^[a-f0-9-]{36}$/.test(id)) throw Error('Informe o ID do recibo da carteira.')
      const job = await send<Job>(null, '/tests/' + id)
      if (job.requestId !== id || !job.period?.revision) throw Error('Recibo de outra modalidade.')
      const preview = await send<Preview>({ op: 'revision', revision: job.period.revision })
      if (
        preview.bankId !== job.bankId ||
        preview.recordId !== job.recordId ||
        preview.revision !== job.period.revision
      )
        throw Error('O recibo diverge da revisão.')
      setSource({ job, preview })
      remember(id)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }
  const job = source?.job
  const book = job?.report?.paper ?? job?.paper
  const shadow = job?.report?.shadow ?? job?.shadow
  const members = source?.preview.members ?? []
  const events = book?.recent?.filter((e) => panel !== 'executions' || e.filled != null)
  return (
    <dialog
      className="ev-dialog alg-campaign"
      ref={dialog}
      onClose={close}
      aria-label="Carteira .alg isolada"
      onPointerDown={(e) => e.stopPropagation()}
      onDoubleClick={(e) => e.stopPropagation()}
    >
      <header>
        <strong>Carteira .alg · {panel}</strong>
        <button type="button" onClick={() => dialog.current?.close()}>
          Fechar
        </button>
      </header>
      <div className="ev-content">
        <p>Consulta de simulação isolada. Os saldos da conta selecionada permanecem separados.</p>
        <label>
          Recibo do Databank{' '}
          <input
            value={id}
            size={36}
            disabled={busy}
            onChange={(e) => {
              setId(e.target.value.trim())
              setSource(undefined)
            }}
          />
        </label>
        <button type="button" disabled={busy || !id} onClick={() => void read()}>
          Consultar recibo
        </button>
        {error && <p role="alert">{error}</p>}
        {source && job && (
          <>
            <h3>
              {source.preview.name} · {job.period.paperRun ? 'Monitor Paper' : 'Histórico'} · {job.status}
            </h3>
            <p>
              Revisão {source.preview.revision} · {members.length - source.preview.policy.exclude.length}{' '}
              setups ativos na revisão
            </p>
            {job.awaiting && (
              <p>
                Próximo fechamento {date(job.awaiting)} UTC · {job.management}
              </p>
            )}
            {(job.error || job.feedError) && <p role="alert">{job.error || job.feedError}</p>}
            {job.report?.approval.map((r) => (
              <p role="alert" key={r}>
                {r}
              </p>
            ))}
            {book && (
              <Summary book={book} title={job.period.paperRun ? 'Monitor Paper' : 'Paper histórico'} />
            )}
            {shadow && <Summary book={shadow} title="Shadow Portfolio" />}
            {(panel === 'signals' || panel === 'executions') && (
              <>
                <h4>
                  Últimos 50 eventos · {panel === 'executions' ? 'apenas execuções' : 'inclui recusas'} · UTC
                </h4>
                {events?.length ? (
                  events.map((e) => {
                    const m = members.find((x) => x.key === e.key)
                    return (
                      <p key={e.event + e.kind}>
                        {date(e.at)} · {m?.name} · {m?.symbol} {m?.interval} · {e.kind} {e.side} · {e.price} ·{' '}
                        {e.rejected ?? e.reason ?? 'admitida'} · lote {e.filled ?? '—'} · taxa {e.fee ?? '—'}
                      </p>
                    )
                  })
                ) : (
                  <p>Sem eventos disponíveis.</p>
                )}
              </>
            )}
            <Evidence title="Regras da campanha e exclusões" value={source.preview.policy} />
            <Evidence title="Posições virtuais" value={book?.positions} />
            <details>
              <summary>Setup, paridade e Strategy Health · Observe</summary>
              {members.map((m) => (
                <Evidence
                  key={m.key}
                  title={m.name + ' · ' + m.symbol + ' ' + m.interval}
                  value={{
                    setup: m,
                    report: job.results.find((r) => r.key === m.key),
                    entries: book?.byMember[m.key] ?? 0,
                    observe: book?.health?.[m.key],
                    shadow: shadow?.health?.[m.key],
                    position: book?.positions[m.key],
                  }}
                />
              ))}
            </details>
          </>
        )}
      </div>
    </dialog>
  )
}

export function DatabankPortfolio({ record, text }: { record?: Choice; text?: string }) {
  const [preview, setPreview] = useState<Preview>()
  const [choices, setChoices] = useState<{ choices: Choice[]; policy: object }>()
  const [job, setJob] = useState<Job>()
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState('')
  const [omit, setOmit] = useState<number[]>([])
  const [saved, setSaved] = useState<string>()
  const [receipt, setReceipt] = useState('')
  const form = useRef<HTMLFormElement>(null)
  const storage = record && 'syfra.alg.run.' + record.bankId + '.' + record.recordId
  const working = job?.status === 'running' || job?.status === 'queued'
  useEffect(() => {
    try {
      if (storage) setSaved(localStorage.getItem(storage) ?? undefined)
    } catch {
      /* optional */
    }
  }, [storage])
  useEffect(() => {
    if (!working || !job || !preview) return
    const ctl = new AbortController()
    const timer = setTimeout(
      async () => {
        try {
          const result = await send<Job>(null, '/tests/' + job.requestId, ctl.signal)
          if (result.requestId !== job.requestId || result.period.revision !== preview.revision)
            throw Error('Recibo divergente.')
          if (!ctl.signal.aborted) {
            setJob(result)
            setNotice('')
          }
        } catch (err) {
          if (!ctl.signal.aborted) {
            setNotice(String(err))
            setJob({ ...job })
          }
        }
      },
      job.period.paperRun ? 5000 : 2000,
    )
    return () => {
      clearTimeout(timer)
      ctl.abort()
    }
  }, [job, preview, working])

  async function act(callback: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setNotice('')
    setConfirm('')
    try {
      await callback()
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }
  function show(p: Preview) {
    if (!p?.revision || !p.members?.length || !p.policy) throw Error('Prévia da carteira inválida.')
    setPreview(p)
    setOmit(p.policy.exclude)
    setChoices(undefined)
    setJob(undefined)
  }
  async function review(data: unknown) {
    const result = await send<Preview | { choices: Choice[]; policy: object }>(data)
    if ('choices' in result) setChoices(result)
    else show(result)
  }
  async function inspect() {
    if (text) return review({ op: 'resolve', text })
    const f = new FormData(form.current!)
    const policy: Record<string, unknown> = {
      sizing: f.get('sizing'),
      workers: Number(f.get('workers')),
      exclude: omit,
    }
    for (const key of ['reference', 'capital', 'shadowCapital', 'minPF'])
      if (f.get(key)) policy[key] = Number(f.get(key))
    if (f.get('source')) policy.source = 'bybit_api'
    if (f.get('public')) policy.paperFeed = 'bybit-public'
    if (f.get('period') === 'original') policy.original = true
    else if (f.get('period') === 'manual') {
      const dates = testDates(String(f.get('start')), String(f.get('end')))
      if (!dates) throw Error('Informe as datas UTC.')
      policy.start = dates.startMs
      policy.end = dates.endMs
    } else policy.days = Number(f.get('days'))
    if (f.get('whatIf')) policy.whatIf = JSON.parse(String(f.get('whatIf')))
    return review({ op: 'preview', ...record, policy })
  }
  async function restore(id: string) {
    if (!/^[a-f0-9-]{36}$/.test(id)) throw Error('Identificador inválido.')
    const run = await send<Job>(null, '/tests/' + id)
    if (
      run.requestId !== id ||
      (record && (run.bankId !== record.bankId || run.recordId !== record.recordId))
    )
      throw Error('Recibo de outra campanha.')
    show(await send<Preview>({ op: 'revision', revision: run.period.revision }))
    setJob(run)
    remember(id)
  }
  async function execute() {
    if (!preview) return
    const { revision, bankId, recordId } = preview
    if (confirm === 'Solicitar autorização Live') {
      const result = await send<{ reason: string }>({ op: 'live-review', revision, run: job?.requestId })
      setNotice('Solicitação local registrada. ' + result.reason)
      return
    }
    if (['pause', 'drain', 'running'].includes(confirm)) {
      await send({ op: 'manage', revision, requestId: job?.requestId, mode: confirm })
      return
    }
    const resume = confirm === 'Recuperar Monitor'
    const requestId = resume ? job!.requestId : crypto.randomUUID()
    const paperRun = resume ? job!.period.paperRun : undefined
    const result = await send<Job>(
      { requestId, revision, paperRun },
      '/' + bankId + '/records/' + recordId + '/tests',
    )
    if (result.requestId !== requestId || result.period.revision !== revision)
      throw Error('Revisão inesperada.')
    setJob(result)
    remember(requestId)
    setSaved(requestId)
    try {
      localStorage.setItem('syfra.alg.run.' + bankId + '.' + recordId, requestId)
    } catch {
      /* optional */
    }
  }
  const p = preview?.policy
  const invalid =
    preview &&
    (preview.issues.length > 0 || preview.members.some((m) => !omit.includes(m.index) && m.issues.length))
  const action = (key: string, label = key) => (
    <button type="button" className="st-action" disabled={busy} onClick={() => setConfirm(key)}>
      {label}
    </button>
  )
  const report = job?.report
  return (
    <section className="databank-factory alg-campaign" aria-label="Campanha de carteira AlgoMaker">
      {!preview && !text && (
        <details open={!!omit.length}>
          <summary>Criar campanha · regras originais</summary>
          <form
            ref={form}
            onSubmit={(e) => {
              e.preventDefault()
              void act(inspect)
            }}
          >
            <div className="databank-dates">
              <label>
                Período{' '}
                <select name="period">
                  <option value="recent">Dias UTC completos</option>
                  <option value="original">Original</option>
                  <option value="manual">Datas UTC</option>
                </select>
              </label>
              <label>
                Dias <input type="number" min="1" name="days" defaultValue="180" />
              </label>
              <label>
                De <input type="date" name="start" />
              </label>
              <label>
                Até <input type="date" name="end" />
              </label>
              <label>
                Workers <input type="number" name="workers" min="1" max="8" defaultValue="1" />
              </label>
              <label>
                Referência USDT <input type="number" step="any" name="reference" placeholder="Do arquivo" />
              </label>
              <label>
                Backtest USDT <input type="number" step="any" name="capital" placeholder="Referência" />
              </label>
              <label>
                Dimensionamento{' '}
                <select name="sizing">
                  <option value="original">Original</option>
                  <option value="proportional">Proporcional</option>
                </select>
              </label>
              <label>
                Shadow proporcional USDT{' '}
                <input type="number" name="shadowCapital" step="any" placeholder="Opcional" />
              </label>
              <label>
                PF mínimo <input type="number" step="any" name="minPF" placeholder="Opcional" />
              </label>
              <label>
                WhatIf · JSON <input name="whatIf" placeholder="Opcional" />
              </label>
              <label>
                <input type="checkbox" name="source" /> Confirmo Bybit Linear se faltar origem
              </label>
              <label>
                <input type="checkbox" name="public" /> Coletar LAST, MARK e funding públicos da Bybit ao
                iniciar o Monitor Paper
              </label>
            </div>
            <button type="submit" className="st-action" disabled={busy}>
              Verificar compatibilidade
            </button>
          </form>
        </details>
      )}
      {!preview && text && (
        <button
          type="button"
          className="st-action"
          data-alg-preview
          disabled={busy}
          onClick={() => void act(inspect)}
        >
          Verificar carteira no Databank
        </button>
      )}
      {!preview && !text && (
        <details>
          <summary>Consultar recibo anterior</summary>
          <label>
            ID do teste ou Monitor Paper{' '}
            <input value={receipt} onChange={(e) => setReceipt(e.target.value)} />
          </label>
          <button
            type="button"
            className="worker-link"
            disabled={busy || !receipt}
            onClick={() => void act(() => restore(receipt.trim()))}
          >
            Consultar
          </button>
        </details>
      )}
      {!preview && saved && (
        <button type="button" className="worker-link" onClick={() => void act(() => restore(saved))}>
          Reabrir último recibo
        </button>
      )}
      {choices && (
        <>
          <p>Há mais de um registro. Selecione a origem.</p>
          {choices.choices.map((c) => (
            <button
              className="worker-link"
              key={c.bankId + c.recordId}
              onClick={() => void act(() => review({ op: 'preview', ...c, policy: choices.policy }))}
            >
              {c.bank} · {c.name} · {c.recordId}
            </button>
          ))}
        </>
      )}
      {busy && <span role="status">Verificando…</span>}
      {notice && <p role="alert">{notice}</p>}
      {preview && p && (
        <>
          <strong>
            {preview.name} · {preview.members.length - p.exclude.length} de {preview.members.length} setups
          </strong>
          <small>
            Banco {preview.bankId} · ID {preview.recordId} · AlgoMaker {preview.engine} · Sem otimização
          </small>
          <p>
            {date(preview.start)} até {date(preview.end)} UTC exclusivo · Retrospectivo · {p.workers} workers
          </p>
          <p>
            Referência {fmt(p.reference)} · Capital do teste {fmt(p.capital)} USDT ·{' '}
            {p.sizing === 'original' ? 'Original' : 'Proporcional'} · 1× · Observe
            {p.shadowCapital ? ' · Shadow ' + fmt(p.shadowCapital) + ' USDT' : ''}
          </p>
          <small>Limites e custos por contrato · Sem redistribuição · Sem autorização Live</small>
          <small>
            Feed Paper · {p.paperFeed === 'bybit-public' ? 'Consulta pública Bybit' : 'Lotes locais'}
          </small>
          <Evidence
            title="Revisão, exclusões e limites"
            value={{ revision: preview.revision, sha256: preview.sha256, ...p }}
          />
          {preview.issues.map((issue) => (
            <p role="alert" key={issue}>
              {issue}
            </p>
          ))}
          {job && (
            <p role="status">
              {job.status} · {job.processed}/{job.total} {job.contract} {job.last} · {job.requestId}
            </p>
          )}
          {job?.error && <p role="alert">{job.error}</p>}
          {job?.awaiting && (
            <p>
              Aguardando lote de {date(job.awaiting)} UTC · {job.management}
            </p>
          )}
          {job?.feedError && <p role="alert">{job.feedError}</p>}
          {job?.paper && <Summary book={job.paper} title="Monitor Paper" />}
          {job?.shadow && <Summary book={job.shadow} title="Shadow Portfolio" />}
          {report && (
            <>
              <strong>Revisar carteira · Evidências</strong>
              <p>
                Paridade {report.replay?.matched ?? 0}/{job.total} · {report.replay?.count ?? '—'} operações
              </p>
              <Evidence
                title="Referência AlgoMaker e replay Factory"
                value={{ native: report.native, replay: report.replay }}
              />
              {report.paper && <Summary book={report.paper} title="Paper histórico" />}
              {report.shadow && <Summary book={report.shadow} title="Shadow Portfolio" />}
              {report.approval.map((reason) => (
                <p key={reason} role="alert">
                  {reason}
                </p>
              ))}
              <small>
                BingX ·{' '}
                {report.bingx?.status === 'ready'
                  ? report.bingx.listed + ' setups com par de símbolos. '
                  : ''}
                {report.live}
              </small>
              <button
                className="worker-link"
                type="button"
                onClick={() => {
                  const url = URL.createObjectURL(
                    new Blob([JSON.stringify({ schema: 'alg.v1', preview, job, authorization: 'none' })], {
                      type: 'application/json',
                    }),
                  )
                  const link = document.createElement('a')
                  link.href = url
                  link.download = 'alg-' + preview.revision.slice(0, 12) + '.json'
                  link.click()
                  setTimeout(() => URL.revokeObjectURL(url), 1000)
                }}
              >
                Salvar recibo da carteira
              </button>
            </>
          )}
          <details>
            <summary>Setups, custos, aquecimento e Strategy Health</summary>
            {preview.members.map((m) => {
              const row = job?.results.find((r) => r.key === m.key)
              return (
                <details key={m.key} className="databank-result">
                  <summary>
                    {m.name} · {m.symbol} {m.interval} ·{' '}
                    {omit.includes(m.index)
                      ? 'Excluído'
                      : m.issues.join(' · ') ||
                        row?.error ||
                        (row?.parity ? 'Paridade verificada' : 'Revisar')}
                  </summary>
                  <p>
                    {m.origin} · {m.execution} · Quantidade original {m.quantity ?? 'dinâmica'}
                  </p>
                  <p>
                    Maker {m.costs.maker_fee} · Taker {m.costs.taker_fee} · Slippage {m.costs.slippage_bps}{' '}
                    bps
                  </p>
                  {row && (
                    <p>
                      {row.bars} barras · Aquecimento {row.warmup}/{row.required} · Entradas{' '}
                      {report?.paper?.byMember[m.key] ?? 0}
                    </p>
                  )}
                  <Evidence
                    title="Prévia no último fechamento · lote, nominal, margem e mínimos"
                    value={m.estimate}
                  />
                  <Evidence title="Catálogo BingX · sem autorização" value={report?.bingx?.members[m.key]} />
                  <Evidence title="Recibo e primeira divergência" value={row} />
                  <Evidence title="Quantidade, margem e mínimos" value={report?.paper?.first[m.key]} />
                  <Evidence
                    title="Shadow · mínimos e recusas"
                    value={report?.shadow && [report.shadow.first[m.key], report.shadow.health[m.key]]}
                  />
                  <Evidence
                    title="Strategy Health · Observe"
                    value={(report?.paper ?? job?.paper)?.health?.[m.key]}
                  />
                  <Evidence title="Posição virtual" value={(report?.paper ?? job?.paper)?.positions[m.key]} />
                  {!working && (
                    <label>
                      <input
                        type="checkbox"
                        checked={omit.includes(m.index)}
                        onChange={(e) => {
                          setConfirm('')
                          setOmit(e.target.checked ? [...omit, m.index] : omit.filter((i) => i !== m.index))
                        }}
                      />{' '}
                      Excluir em nova revisão
                    </label>
                  )}
                </details>
              )
            })}
          </details>
          <div className="research-editor-buttons">
            {working && job?.period.paperRun && (
              <>
                {action('pause', 'Pausar entradas')}
                {action('running', 'Retomar')}
                {action('drain', 'Drenar')}
              </>
            )}
            {!working && (
              <>
                <button
                  type="button"
                  className="worker-link"
                  onClick={() => {
                    setConfirm('')
                    setPreview(undefined)
                    setJob(undefined)
                    setOmit([])
                  }}
                >
                  Voltar
                </button>
                {JSON.stringify([...omit].sort((a, b) => a - b)) !== JSON.stringify(p.exclude) ? (
                  <button
                    type="button"
                    className="st-action"
                    disabled={busy}
                    onClick={() => {
                      const { mode, health, venue, leverage, authorization, optimization, ...raw } =
                        p as typeof p & Record<string, unknown>
                      void act(() =>
                        review({
                          op: 'preview',
                          bankId: preview.bankId,
                          recordId: preview.recordId,
                          policy: { ...raw, exclude: omit },
                        }),
                      )
                    }}
                  >
                    Nova revisão · manter capital sem redistribuir
                  </button>
                ) : (
                  !invalid && (
                    <>
                      {!job?.period.paperRun && action('Backtest')}
                      {job?.status === 'failed' && job.period.paperRun && action('Recuperar Monitor')}
                      {report && !report.approval.length && job.status === 'completed' && (
                        <>
                          <small>Para iniciar no Paper, selecione a campanha em Campanhas do syfra.</small>
                          {action('Solicitar autorização Live')}
                        </>
                      )}
                    </>
                  )
                )}
              </>
            )}
          </div>
          {confirm && (
            <div className="worker-period" role="alertdialog" aria-label="Confirmar ação da carteira">
              <p>
                {confirm} · {preview.name} · revisão {preview.revision.slice(0, 12)} · {fmt(p.capital)} USDT
              </p>
              <p>Sem ordens reais. Uma solicitação Live exige aprovação independente.</p>
              <button type="button" className="st-action" onClick={() => void act(execute)}>
                Confirmar
              </button>
              <button type="button" className="worker-link" onClick={() => setConfirm('')}>
                Cancelar
              </button>
            </div>
          )}
        </>
      )}
    </section>
  )
}
