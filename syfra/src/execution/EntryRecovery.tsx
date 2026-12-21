import type { ExecutionFeed } from './useExecution'
import { utcTime } from './presentation'

export function EntryRecovery({ execution: e }: { execution: ExecutionFeed }) {
  const a = e.account
  const entry = a?.pendingEntry
  if (!a?.connected || a.venue !== 'bingx' || e.view.venue !== a.venue ||
    (e.view.accountId && e.view.accountId !== a.id) || !entry ||
    a.entryHold !== 'order-pending-reconciliation') return null
  const waiting = (a.positionSnapshotMs ?? 0) < entry.eligibleAtMs
  const disabled = Boolean(waiting || e.busy || e.readError || e.status?.liveError)
  return (
    <details className="pp-recovery" key={[a.accountTag, a.id, a.environment, a.mode, entry.clientId].join('/')}>
      <summary>Reconciliar entrada · {entry.symbol}</summary>
      <p>Conta {a.alias} · BingX {a.environment}. Verificação automática a partir de {utcTime(entry.eligibleAtMs)}.</p>
      <p>O Syfra só libera a reserva se confirmar duas vezes que a conta está sem posições e ordens abertas
        e não encontrar a entrada nem execuções. Não reenvia o sinal nem cancela ordens.</p>
      <p>{a.mode === 'live' ? 'A autorização Live continua válida para novos sinais.' :
        'Esta ação mantém o Live desarmado.'}</p>
      <form onSubmit={event => {
        event.preventDefault()
        if (disabled) return
        const form = event.currentTarget
        const token = String(new FormData(form).get('authorization') ?? '')
        form.reset()
        void e.submit({ action: 'reconcile-entry', accountId: a.id, clientId: entry.clientId }, token)
      }}>
        <label>Token de autorização local
          <input type="password" name="authorization" required autoComplete="off" disabled={disabled} />
        </label>
        <button type="submit" className="st-action" disabled={disabled}>
          {waiting ? 'Aguardando vencimento' : e.busy ? 'Consultando…' : 'Consultar BingX e reconciliar'}
        </button>
      </form>
      {e.message && <p className="pp-error" role="status">{e.message}</p>}
    </details>
  )
}
