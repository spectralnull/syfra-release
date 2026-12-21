import { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { CampaignScopeContext, campaignFetch } from '@syfra/research/campaignScope'
import { MonitorControls } from '@syfra/strategies/control/MonitorControls'
import { isMonitorAction, isWorkerCommand } from '@syfra/strategies/control/contract'
import { useWorkerControl } from '@syfra/strategies/control/useWorkerControl'
import { OperatorFlow, FlowBrand } from './operator-flow'
import '@syfra/shell/shell.css'
import '@syfra/shell/accounts.css'
import '@syfra/strategies/strategies.css'
import '@syfra/strategies/control/control.css'
import './monitor-session.css'

interface Session { scope: string; session: string }

const cacheKey = 'syfra.windows.operator-session.v1'
const reopen = 'Abra 3:flow pelo syfra.exe ou pelo Open-Syfra.ps1.'
function validSession(raw: unknown): raw is Session {
  if (!raw || typeof raw !== 'object' || !('scope' in raw) || !('session' in raw)) return false
  return typeof raw.session === 'string' && /^[a-f0-9]{64}$/.test(raw.session) &&
    typeof raw.scope === 'string' && /^(?:paper|(?:bybit\/(?:mainnet|testnet)|bingx\/(?:mainnet|vst))\/[A-Za-z0-9_-]{1,64})$/.test(raw.scope)
}

function forgetSession() {
  try { sessionStorage.removeItem(cacheKey) } catch { /* Session storage may be unavailable. */ }
}

function MonitorSession({ session }: { session: Session }) {
  const [expired, setExpired] = useState(false)
  const request = useCallback<typeof campaignFetch>(async (scope, path, options) => {
    if (scope !== session.scope) throw Error('Destino de campanha inválido.')
    const method = options.method ?? 'GET'
    const control = path === '/api/strategies/control'
    const route = path.split('?', 1)[0]
    const read = route === '/api/strategies/signals' || route === '/api/strategies/signals/detail' ||
      (scope === 'paper' ? path === '/api/strategies/portfolio' : path === '/api/execution?scope=live')
    if (!control && !(read && method === 'GET')) throw Error('Recurso indisponível nesta sessão.')
    if (method === 'POST') {
      const command = typeof options.body === 'string' && JSON.parse(options.body)
      if (!isWorkerCommand(command) || !isMonitorAction(command.action)) throw Error('Comando inválido para o Monitor.')
    } else if (method !== 'GET') throw Error('Método de consulta inválido.')
    const headers = new Headers(options.headers)
    headers.set('X-Syfra-Session', session.session)
    const response = await campaignFetch(scope, path, { ...options, headers, credentials: 'omit', redirect: 'error' })
    if (response.status === 403 && response.headers.get('X-Syfra-Session-State') === 'expired') {
      forgetSession()
      setExpired(true)
    }
    return response
  }, [session])
  const [view, setView] = useState<'Actions' | '3:flow'>('3:flow')
  useEffect(() => { document.title = view + ' · syfra' }, [view])
  const workers = useWorkerControl(!expired, request)
  const { status, sending, pending, readError, notice } = workers
  const paper = session.scope === 'paper'
  const [venue, environment, accountId] = session.scope.split('/')
  const account = paper ? status?.paperWalletId || 'Paper' : accountId + ' · ' + (venue === 'bingx' ? 'BingX' : 'Bybit') + ' ' + environment
  const samePending = pending && 'action' in pending && isMonitorAction(pending.action) &&
    pending.campaignId === status?.campaignId && (!paper || pending.paperWalletId === status?.paperWalletId)
  if (expired) return <p className="operator-message" role="alert">Sessão expirada. {reopen}</p>
  if (view === '3:flow') return <div className="operator-shell">
    <OperatorFlow scope={session.scope} request={request} walletId={status?.paperWalletId ?? null}
      campaignId={status?.campaignId ?? null} onActions={() => setView('Actions')}/>
  </div>
  return <div className="operator-shell">
    <nav className="operator-toolbar" aria-label="Workspace">
      <FlowBrand/>
      <strong className="operator-tab current">Actions</strong>
      <button className="operator-tab" type="button" onClick={() => setView('3:flow')}>3:flow</button>
      <span className="operator-account">{account}</span>
    </nav>
    <main className="operator-actions"><section aria-label="Actions do Monitor">
      <h1>Actions <small>:: Monitor</small></h1>
      <dl className="account-fields">
        <dt>Conta</dt><dd>{account}</dd>
        {status && <>
          <dt>Campanha</dt><dd>{status.campaignId || 'Nenhuma campanha selecionada'}</dd>
          <dt>Monitor</dt><dd>{status.monitorPaused ? 'Pausado' : status.executor.state} <small>· rev {status.revision}</small></dd>
        </>}
      </dl>
      {!status && !readError && <p role="status">Consultando o Monitor…</p>}
      {readError && <p role="alert">{readError} <button className="st-action" onClick={workers.refresh}>Atualizar</button></p>}
      <MonitorControls key={[session.scope, status?.campaignId, status?.revision].join('/')} workers={workers}
        selectedWallet={paper ? status?.paperWalletId ?? null : undefined}
        disabled={Boolean(readError || sending || pending)} />
      {notice && <p role="status">{notice}</p>}
      {pending && !sending && <div className="st-playback">
        {samePending && <button className="st-action" disabled={Boolean(readError)} onClick={workers.retry}>Repetir pedido pendente</button>}
        <button className="st-action" onClick={workers.dismissPending}>Dispensar aviso de pedido pendente</button>
      </div>}
    </section></main>
  </div>
}

async function openSession(): Promise<Session> {
  const ticket = new URLSearchParams(window.location.hash.slice(1)).get('ticket')
  window.history.replaceState(null, '', window.location.pathname)
  if (!ticket) {
    let cached: unknown = null
    try { cached = JSON.parse(sessionStorage.getItem(cacheKey) ?? 'null') } catch { /* no stored session */ }
    if (validSession(cached)) return cached
    throw Error(reopen)
  }
  forgetSession()
  const response = await fetch('/api/session', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ticket }),
    cache: 'no-store', credentials: 'omit', redirect: 'error',
  })
  if (!response.ok) throw Error('Sessão indisponível. ' + reopen)
  const result: unknown = await response.json()
  if (!validSession(result)) throw Error('A sessão retornou uma conta inválida.')
  try { sessionStorage.setItem(cacheKey, JSON.stringify(result)) } catch { /* reload will require the launcher */ }
  return result
}

const root = createRoot(document.querySelector('#root')!)
root.render(<p className="operator-message" role="status">Abrindo 3:flow…</p>)
openSession().then(session => {
  root.render(<CampaignScopeContext.Provider value={session.scope}>
    <MonitorSession session={session} />
  </CampaignScopeContext.Provider>)
}).catch(error => {
  const message = error instanceof Error ? error.message : 'Não foi possível abrir a sessão.'
  root.render(<p className="operator-message" role="alert">{message}</p>)
})
