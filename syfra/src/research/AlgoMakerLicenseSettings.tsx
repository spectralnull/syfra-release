import { useEffect, useRef, useState, type FormEvent } from 'react'

interface LicenseStatus {
  active: boolean
  plan: string | null
  expiresAt: string | null
  canExportAlg: boolean
}

export async function requestAlgoMakerLicense(signal: AbortSignal, licenseKey?: string): Promise<LicenseStatus> {
  const activate = licenseKey !== undefined
  const response = await fetch('/api/strategies/research/databanks/license', {
    method: activate ? 'POST' : 'GET', signal, cache: 'no-store', credentials: 'same-origin',
    ...(activate && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ licenseKey }) }),
  })
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    const message = typeof data?.error === 'string' ? data.error : ''
    throw Error(message && (!licenseKey || !message.includes(licenseKey)) ? message : 'Falha ao consultar a licença do AlgoMaker.')
  }
  if (typeof data?.active !== 'boolean' || typeof data.canExportAlg !== 'boolean' ||
      !(data.plan === null || typeof data.plan === 'string') ||
      !(data.expiresAt === null || typeof data.expiresAt === 'string'))
    throw Error('O AlgoMaker devolveu um estado de licença inválido.')
  const { active, plan, expiresAt, canExportAlg } = data
  return { active, plan, expiresAt, canExportAlg }
}

function LicensePanel() {
  const [status, setStatus] = useState<LicenseStatus | null>(null)
  const [busy, setBusy] = useState<'read' | 'activate' | null>('read')
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  const input = useRef<HTMLInputElement>(null)
  async function update(licenseKey?: string) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setBusy(licenseKey ? 'activate' : 'read')
    setError('')
    try {
      const next = await requestAlgoMakerLicense(controller.signal, licenseKey)
      if (!controller.signal.aborted) setStatus(next)
    } catch (failure) {
      if (!controller.signal.aborted) {
        setStatus(null)
        setError(failure instanceof Error ? failure.message : 'Serviço de licença indisponível.')
      }
    } finally {
      if (!controller.signal.aborted) {
        setBusy(null)
        request.current = null
      }
    }
  }
  useEffect(() => {
    void update()
    return () => request.current?.abort()
  }, [])
  function activate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy === 'activate' || !input.current) return
    const key = input.current.value.trim()
    input.current.value = ''
    if (!key) {
      setError('Digite a chave de licença do AlgoMaker.')
      input.current.focus()
      return
    }
    void update(key)
  }
  return <div className="account-settings">
    <form onSubmit={activate} autoComplete="off">
      <label>Chave de licença
        <input ref={input} type="password" autoComplete="off" autoCapitalize="none" spellCheck={false}
          required disabled={busy === 'activate'} />
      </label>
      <button type="submit" className="st-action st-action-accent" disabled={busy === 'activate'}>Ativar licença</button>
    </form>
    {busy && <p className="account-message" role="status">{busy === 'activate' ? 'Ativando licença…' : 'Consultando licença…'}</p>}
    {!busy && status && <div role="status">
      <dl className="account-balance">
        <div><dt>Licença</dt><dd>{status.active ? 'Ativa' : 'Inativa'}</dd></div>
        {status.plan && <div><dt>Plano</dt><dd>{status.plan}</dd></div>}
        {status.expiresAt && <div><dt>Validade</dt><dd><time dateTime={status.expiresAt}>{status.expiresAt}</time></dd></div>}
        <div><dt>Exportação .alg</dt><dd>{status.canExportAlg ? 'Disponível' : 'Indisponível'}</dd></div>
      </dl>
    </div>}
    {error && <p className="account-message error" role="alert">{error}</p>}
    {error && !busy && <button type="button" className="st-action" onClick={() => void update()}>Consultar estado</button>}
  </div>
}

export function AlgoMakerLicenseSettings() {
  const [open, setOpen] = useState(false)
  return <details className="settings-disclosure" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Licença do AlgoMaker</summary>
    {open && <LicensePanel />}
  </details>
}
