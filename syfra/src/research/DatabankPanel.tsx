import { useEffect, useRef, useState } from 'react'
import { FiDownload, FiUpload } from 'react-icons/fi'
import { DatabankPortfolio, PortfolioReader } from './DatabankPortfolio'
import { DatabankTest } from './DatabankTest'
import {
  checkAlgFile, exportAlg, importAlg, isDatabankRecord, listDatabanks, listRecords, recordPageSize,
  type Databank, type DatabankRecord, type ImportResult,
} from './databankClient'

function errorText(error: unknown) {
  return error instanceof Error ? error.message : 'Não foi possível concluir a operação no Databank.'
}
const selectionKey = 'syfra.databank.selection.v1'
function previousSelection(): { bankId?: string; offset?: number; recordId?: string } {
  try { return JSON.parse(sessionStorage.getItem(selectionKey) ?? '{}') ?? {} } catch { return {} }
}
function recordLabel(record: DatabankRecord) {
  if (record.kind === 'portfolio')
    return record.name + ' · carteira' + (record.memberCount == null ? '' : ' · ' + record.memberCount + ' estratégias')
  return [record.name, 'estratégia', record.symbol, record.interval].filter(Boolean).join(' · ')
}

export function DatabankPanel() {
  const [banks, setBanks] = useState<Databank[] | null>(null)
  const [bankId, setBankId] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    setError('')
    listDatabanks(controller.signal).then(data => {
      if (controller.signal.aborted) return
      const saved = previousSelection().bankId
      const next = data.banks.find(b => b.id === saved) ?? data.banks.find(b => b.id === data.activeBankId) ?? data.banks[0]
      setBanks(data.banks)
      setBankId(next?.id ?? '')
    }).catch(e => { if (!controller.signal.aborted) setError(errorText(e)) })
    return () => controller.abort()
  }, [attempt])

  return <section className="saved-campaigns databank-panel" aria-label="Databank do AlgoMaker">
    {error ? <p className="research-notice" role="alert">{error}{' '}
      <button type="button" className="worker-link" onClick={() => setAttempt(attempt + 1)}>Tentar novamente</button>
    </p> : !banks ? <p role="status">Consultando Databanks…</p> : banks.length === 0 ?
      <p>Nenhum Databank disponível no AlgoMaker.</p> : <>
      <label>Databank
        <select aria-label="Databank" value={bankId} onChange={e => setBankId(e.target.value)}>
          {banks.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}
        </select>
      </label>
      <BankRecords key={bankId} bankId={bankId} />
    </>}
  </section>
}

function BankRecords({ bankId }: { bankId: string }) {
  const [saved] = useState(() => previousSelection())
  const [offset, setOffset] = useState(saved.bankId === bankId && Number.isSafeInteger(saved.offset) && (saved.offset ?? 0) >= 0 ? saved.offset! : 0)
  const [selection, setSelection] = useState(saved.bankId === bankId ? saved.recordId ?? '' : '')
  const [page, setPage] = useState<Awaited<ReturnType<typeof listRecords>> | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [loadError, setLoadError] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [operation, setOperation] = useState<'import' | 'export' | null>(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const upload = useRef<HTMLInputElement>(null)
  const inFlight = useRef<AbortController | null>(null)
  const pendingId = useRef<{ file: File; id: string } | null>(null)
  const [receipt, setReceipt] = useState<ImportResult | null>(() => {
    try {
      const raw = JSON.parse(sessionStorage.getItem('syfra.databank.imported.v1') ?? 'null') as ImportResult | null
      return raw?.bankId === bankId && isDatabankRecord(raw.record) && raw.record.id === saved.recordId &&
        Number.isSafeInteger(raw.verifiedMembers) && (raw.sha256 === undefined || /^[a-f0-9]{64}$/i.test(raw.sha256))
        ? raw : null
    } catch { return null }
  })
  const imported = receipt?.record
  useEffect(() => {
    const controller = new AbortController()
    setPage(null)
    setLoadError('')
    listRecords(bankId, offset, controller.signal).then(data => {
      if (controller.signal.aborted) return
      if (!data.records.length && offset > 0) { setOffset(0); return }
      setPage(data)
      setSelection(prev => imported?.id === prev || data.records.some(r => r.id === prev) ? prev : data.records[0]?.id ?? '')
    }).catch(e => { if (!controller.signal.aborted) setLoadError(errorText(e)) })
    return () => controller.abort()
  }, [bankId, offset, attempt, imported])
  useEffect(() => () => inFlight.current?.abort(), [])
  useEffect(() => {
    try { sessionStorage.setItem(selectionKey, JSON.stringify({ bankId, offset, recordId: selection })) } catch { /* Tab storage is optional. */ }
  }, [bankId, offset, selection])

  const options = page?.records ?? []
  const records = imported && !options.some(r => r.id === imported.id) ? [imported, ...options] : options
  const chosen = records.find(r => r.id === selection)
  function chooseFile(next?: File) {
    setError('')
    setNotice('')
    setReceipt(null)
    setFile(null)
    if (next) {
      try { checkAlgFile(next); setFile(next) } catch (e) { setError(errorText(e)) }
    }
  }
  async function transfer(action: 'import' | 'export') {
    if (inFlight.current || (action === 'import' ? !file : !chosen)) return
    const controller = new AbortController()
    inFlight.current = controller
    setOperation(action); setError(''); setNotice('')
    try {
      if (action === 'import' && file) {
        const key = 'syfra.databank.pending-import.v1'
        const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
        controller.signal.throwIfAborted()
        const hash = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
        let id = pendingId.current?.file === file ? pendingId.current.id : crypto.randomUUID()
        try {
          const pending = JSON.parse(sessionStorage.getItem(key) ?? 'null')
          if (pending?.bankId === bankId && pending.hash === hash && typeof pending.id === 'string') id = pending.id
          sessionStorage.setItem(key, JSON.stringify({ id, hash, bankId }))
        } catch { /* Keep the request ID in memory when storage is unavailable. */ }
        pendingId.current = { file, id }
        const result = await importAlg(bankId, file, id, hash, controller.signal)
        controller.signal.throwIfAborted()
        setReceipt(result)
        setSelection(result.record.id)
        setFile(null)
        pendingId.current = null
        try {
          if (JSON.parse(sessionStorage.getItem(key) ?? 'null')?.id === id) sessionStorage.removeItem(key)
          sessionStorage.setItem('syfra.databank.imported.v1', JSON.stringify(result))
        } catch { /* The imported record is already in the Databank. */ }
        if (upload.current) upload.current.value = ''
      } else if (chosen) {
        await exportAlg(bankId, chosen, controller.signal)
        if (!controller.signal.aborted) setNotice('Download do arquivo .alg iniciado.')
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(errorText(e))
    } finally {
      inFlight.current = null
      if (!controller.signal.aborted) setOperation(null)
    }
  }
  function changePage(next: number) {
    setSelection(''); setNotice(''); setError(''); setPage(null); setOffset(next)
  }
  return <>
    <div className="databank-upload">
      <label>Arquivo do AlgoMaker
        <input type="file" accept=".alg" ref={upload} disabled={!!operation} onChange={e => chooseFile(e.target.files?.[0])} />
      </label>
      <button type="button" className="st-action" disabled={!!operation || !file} onClick={() => void transfer('import')}>
        <FiUpload />{operation === 'import' ? 'Importando e conferindo…' : 'Importar .alg'}
      </button>
    </div>
    {receipt && <div className="databank-verified"><p role="status"><strong>{recordLabel(receipt.record)}</strong><br />
      {receipt.record.kind === 'portfolio' ? receipt.verifiedMembers + ' de ' + receipt.record.memberCount +
        ' referências verificadas no Databank selecionado.' : 'Estratégia gravada e conferida no Databank selecionado.'}
    </p>
      {receipt.sha256 && <details className="databank-digest">
        <summary>SHA-256 conferido</summary>
        <input aria-label="SHA-256 do arquivo importado" value={receipt.sha256} readOnly onFocus={e => e.currentTarget.select()} />
      </details>}
    </div>}
    {error && <p className="research-notice" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {loadError && <p className="research-notice" role="alert">{loadError}{' '}
      <button type="button" className="worker-link" onClick={() => setAttempt(attempt + 1)}>Atualizar registros</button></p>}
    {!page && !loadError && <p role="status">Lendo registros…</p>}
    {page && !records.length && <p>Nenhuma carteira ou estratégia neste Databank.</p>}
    {records.length > 0 && <>
      <label>Carteira ou estratégia
        <select aria-label="Carteira ou estratégia" value={selection} disabled={!!operation} onChange={e => { setSelection(e.target.value); setNotice(''); setError('') }}>
          {records.map(r => <option key={r.id} value={r.id}>{recordLabel(r)}</option>)}
        </select>
      </label>
      {page && page.total > recordPageSize && <div className="databank-pages" aria-label="Páginas do Databank">
        <button type="button" className="worker-link" disabled={offset === 0 || !!operation} onClick={() => changePage(Math.max(0, offset - recordPageSize))}>Anterior</button>
        <span>{offset + 1}–{Math.min(page.total, offset + page.records.length)} de {page.total}</span>
        <button type="button" className="worker-link" disabled={offset + page.records.length >= page.total || !!operation}
          onClick={() => changePage(offset + recordPageSize)}>Próxima</button>
      </div>}
      {chosen && <>
        <button type="button" className="st-action" disabled={!!operation} onClick={() => void transfer('export')}>
          <FiDownload />{operation === 'export' ? 'Exportando…' : 'Exportar .alg'}
        </button>
        <PortfolioReader panel="Databank" />
        <DatabankPortfolio key={"portfolio-"+chosen.id} record={{bankId,recordId:chosen.id}} />
        {chosen.kind !== 'portfolio' && <DatabankTest key={chosen.id} bankId={bankId} record={chosen} disabled={!!operation} />}
      </>}
    </>}
  </>
}
