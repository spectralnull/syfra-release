import type { LiveAccount } from './contracts'
import { utcTime } from './presentation'

export function BalanceReconciliation({ account, stale }: { account: LiveAccount; stale: boolean }) {
  if (!stale || !account.allocation) return null
  const pending = account.orders.some(order => order.purpose === 'entry' &&
    !['filled', 'rejected', 'cancelled'].includes(order.status))
  return <p className="account-message error" role="status">
    Saldo aguardando atualização. {account.positionSnapshotMs || account.lastReconciledMs
      ? 'Última leitura: ' + utcTime(account.positionSnapshotMs ?? account.lastReconciledMs) + '.'
      : 'Aguardando a primeira conciliação da conta.'}
    {pending && ' A reserva será ajustada quando a corretora confirmar o resultado da ordem.'}
  </p>
}
