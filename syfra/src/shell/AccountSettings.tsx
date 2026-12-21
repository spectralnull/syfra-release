import { useEffect, useRef, useState, type FormEvent } from 'react'
import { FiRefreshCw, FiSettings } from 'react-icons/fi'
import { recordClientDiagnostic, setDiagnosticCondition } from '../diagnostics/client'
import { UtilityDialog } from './UtilityDialog'
import type { ExecutionFeed } from '../execution/useExecution'
import { ExecutionSettings } from '../execution/ExecutionSettings'
import { ResearchSettings } from '../research/ResearchSettings'
import { AlgoMakerLicenseSettings } from '../research/AlgoMakerLicenseSettings'
import type { AccountCommand, AccountStatus, BybitWallet } from '../account/types'

async function accountRequest(
  signal: AbortSignal,
  command?: AccountCommand,
): Promise<AccountStatus> {
  const response = await fetch('/api/account/bybit', {
    method: command ? 'POST' : 'GET',
    headers: command ? { 'Content-Type': 'application/json' } : undefined,
    body: command ? JSON.stringify(command) : undefined,
    credentials: 'same-origin',
    cache: 'no-store',
    signal,
  })
  if (!response.headers.get('Content-Type')?.includes('application/json'))
    throw Error('Start the local syfra server to connect an account.')
  const data = await response.json()
  if (!response.ok || !Object.hasOwn(data, 'wallet'))
    throw Error(data.error ?? 'The account service is unavailable.')
  return data
}

function BybitReader() {
  const request = useRef<AbortController | null>(null)
  const [wallet, setWallet] = useState<BybitWallet | null>(null)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [available, setAvailable] = useState(false)

  async function update(command?: AccountCommand) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    try {
      const state = await accountRequest(controller.signal, command)
      if (controller.signal.aborted) return
      setWallet(state.wallet)
      setAvailable(true)
      setDiagnosticCondition('bybit_reader', null)
    } catch (failure) {
      if (!controller.signal.aborted) {
        setError(failure instanceof Error ? failure.message : 'Account request failed.')
        if (command) recordClientDiagnostic('bybit_reader', failure)
        else setDiagnosticCondition('bybit_reader', failure)
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  useEffect(() => {
    void update()
    return () => request.current?.abort()
  }, [])

  function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    void update({
      action: 'connect',
      environment: fields.get('environment') === 'testnet' ? 'testnet' : 'mainnet',
      apiKey: String(fields.get('apiKey')).trim(),
      apiSecret: String(fields.get('apiSecret')).trim(),
    })
  }
  return (
    <div className="account-settings">
      {wallet ? (
        <>
          <dl className="account-balance">
            <div>
              <dt>Connection</dt>
              <dd>{wallet.environment} / Unified</dd>
            </div>
            <div>
              <dt>USDT equity</dt>
              <dd>
                {wallet.equityUsdt?.toLocaleString('en-US', { maximumFractionDigits: 6 }) ?? '—'}{' '}
                USDT
              </dd>
            </div>
            <div>
              <dt>Last read</dt>
              <dd>{wallet.checkedAt.slice(0, 19).replace('T', ' ')} UTC</dd>
            </div>
          </dl>
          <div className="account-buttons">
            <button
              className="st-action"
              disabled={busy}
              onClick={() => void update({ action: 'refresh' })}
            >
              <FiRefreshCw /> Refresh wallet
            </button>
            <button
              className="st-action"
              disabled={busy}
              onClick={() => void update({ action: 'disconnect' })}
            >
              Disconnect
            </button>
          </div>
        </>
      ) : available ? (
        <form onSubmit={connect} autoComplete="off">
          <label>
            Environment
            <select name="environment" defaultValue="mainnet">
              <option value="mainnet">Mainnet</option>
              <option value="testnet">Testnet</option>
            </select>
          </label>
          <label>
            API key
            <input name="apiKey" type="password" required maxLength={256} spellCheck={false} />
          </label>
          <label>
            API secret
            <input name="apiSecret" type="password" required maxLength={256} spellCheck={false} />
          </label>
          <p>
            Use a Bybit HMAC key with wallet read access. Credentials stay in server memory until
            disconnect or restart.
          </p>
          <button className="st-action st-action-accent" disabled={busy} type="submit">
            Connect account
          </button>
        </form>
      ) : (
        !busy && (
          <button className="st-action" onClick={() => void update()}>
            Retry account service
          </button>
        )
      )}
      {busy && (
        <span className="account-message" role="status">
          Reading account…
        </span>
      )}
      {error && (
        <span className="account-message error" role="alert">
          {error}
        </span>
      )}
    </div>
  )
}

function OptionalBybitReader() {
  const [open, setOpen] = useState(false)
  return (
    <details className="bybit-reader" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Bybit wallet reader · read-only</summary>
      {open && <BybitReader />}
    </details>
  )
}

export function AccountSettings({
  onClose,
  execution,
  onResearch,
  openResearchSettings = false,
}: {
  onClose: () => void
  execution: ExecutionFeed
  onResearch: () => void
  openResearchSettings?: boolean
}) {
  return (
    <UtilityDialog
      className="settings-window"
      title="Settings"
      icon={<FiSettings size={16} />}
      onClose={onClose}
    >
      <div className="settings-content" role="region" aria-label="Settings content" tabIndex={0}>
        <ResearchSettings initiallyOpen={openResearchSettings} />
        <AlgoMakerLicenseSettings />
        <ExecutionSettings execution={execution} onResearch={onResearch} />
        {execution.view.venue === 'bybit' && <OptionalBybitReader />}
      </div>
      {(execution.readError || execution.message) && (
        <div className="settings-feedback">
          <p className="account-message error" role="alert">
            {execution.message || execution.readError}
          </p>
          {execution.readError && (
            <button className="st-action" onClick={() => void execution.refresh()}>
              Refresh execution state
            </button>
          )}
        </div>
      )}
    </UtilityDialog>
  )
}
