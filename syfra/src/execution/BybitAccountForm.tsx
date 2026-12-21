import { useEffect, useRef, useState, type FormEvent } from 'react'
import { recordClientDiagnostic } from '../diagnostics/client'
import type { ExecutionFeed } from './useExecution'

export function BybitAccountForm({ execution, updating = false }: {
  execution: ExecutionFeed
  updating?: boolean
}) {
  const request = useRef<AbortController | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState(false)
  useEffect(() => () => request.current?.abort(), [])

  const unavailable = execution.busy || !!execution.readError || !!execution.status?.liveError
  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (request.current || unavailable) return
    const form = event.currentTarget
    const fields = new FormData(form)
    const body = JSON.stringify({
      apiKey: String(fields.get('apiKey') ?? '').trim(),
      apiSecret: String(fields.get('apiSecret') ?? '').trim(),
    })
    form.reset()
    const controller = new AbortController()
    request.current = controller
    setPending(true)
    setSuccess(false)
    setError('')
    let httpStatus: number | undefined
    try {
      const response = await fetch('/api/execution/accounts/bybit', {
        method: 'POST', mode: 'same-origin', credentials: 'same-origin', cache: 'no-store', redirect: 'error',
        headers: { 'Content-Type': 'application/json' }, body, signal: controller.signal,
      })
      httpStatus = response.status
      const result = await response.json().catch(() => null)
      if (controller.signal.aborted) return
      if (!response.ok || typeof result?.accountId !== 'string' || !result.accountId) {
        setError(typeof result?.error === 'string' ? result.error : 'O serviço local não confirmou o cadastro da Bybit.')
        recordClientDiagnostic('account_connect', undefined, httpStatus)
        return
      }
      setSuccess(true)
      execution.select('bybit', result.accountId, execution.view)
      void execution.refresh()
    } catch {
      if (!controller.signal.aborted) {
        setError('A resposta do serviço local não chegou. Confira o cadastro em Configurações antes de tentar novamente.')
        recordClientDiagnostic('account_connect', undefined, httpStatus)
      }
    } finally {
      request.current = null
      if (!controller.signal.aborted) setPending(false)
    }
  }

  const title = updating ? 'Atualizar credenciais da Bybit Mainnet' : 'Conectar Bybit Mainnet'
  return (
    <form className="exec-section" aria-label={title} onSubmit={connect} autoComplete="off" method="post">
      {!updating && <h3>{title}</h3>}
      <p>{updating
        ? 'Use uma chave HMAC da mesma conta Bybit. O syfra verifica a identidade antes de atualizar as credenciais.'
        : 'Use uma chave HMAC da conta Unified. O syfra verifica a conta e salva as credenciais neste computador para o executor.'}</p>
      <label>API key
        <input type="password" name="apiKey" required maxLength={512} autoComplete="off" spellCheck={false} disabled={pending} />
      </label>
      <label>API secret
        <input type="password" name="apiSecret" required maxLength={512} autoComplete="off" spellCheck={false} disabled={pending} />
      </label>
      <button type="submit" className="st-action st-action-accent" disabled={pending || unavailable}>
        {pending ? 'Verificando conta…' : updating ? 'Verificar e atualizar credenciais' : 'Verificar e conectar'}
      </button>
      {error && <p className="account-message error" role="alert">{error}</p>}
      {success && <p className="account-message" role="status">Credenciais verificadas e salvas.</p>}
    </form>
  )
}

export function UpdateBybitCredentials({ execution }: { execution: ExecutionFeed }) {
  const [open, setOpen] = useState(false)
  return (
    <details className="bybit-credentials" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Atualizar credenciais da Bybit Mainnet</summary>
      {open && <BybitAccountForm execution={execution} updating />}
    </details>
  )
}
