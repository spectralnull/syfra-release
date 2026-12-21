import { useState, type FormEvent } from 'react'
import { decimalText, units, validAmount } from './allocation'
import { BalanceReconciliation } from './BalanceReconciliation'
import type { LiveAccount } from './contracts'
import type { ExecutionFeed } from './useExecution'

export function AllocationSettings({ account, execution }: { account: LiveAccount; execution: ExecutionFeed }) {
  const allocation = account.allocation
  const [manual, setManual] = useState(decimalText(allocation?.manualUsdt) ?? '')
  const [monitor, setMonitor] = useState(decimalText(allocation?.monitorUsdt) ?? '')
  const [token, setToken] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState(false)
  const manualUnits = validAmount(manual, 'allocation') ? units(manual) : null
  const monitorUnits = validAmount(monitor, 'allocation') ? units(monitor) : null
  const equity = units(account.equity), available = units(account.available)
  const manualUsed = units(allocation?.manualUsedUsdt) ?? 0n
  const monitorUsed = units(allocation?.monitorUsedUsdt) ?? 0n
  const unavailable = !account.connected || !!execution.readError || !!execution.status?.liveError
  const problem = manualUnits == null || monitorUnits == null
    ? 'Preencha as duas parcelas em USDT. Use 0 para reservar todo o saldo para um único uso.'
    : !execution.liveStale && (manualUnits < manualUsed || monitorUnits < monitorUsed)
      ? 'A parcela precisa cobrir o valor que já está comprometido.'
      : !execution.liveStale && equity != null && manualUnits + monitorUnits > equity
        ? 'A soma ultrapassa o patrimônio da conta.'
        : !execution.liveStale && available != null && manualUnits + monitorUnits - manualUsed - monitorUsed > available
          ? 'As parcelas ainda livres ultrapassam o saldo disponível da conta.' : null
  async function save(event: FormEvent) {
    event.preventDefault()
    if (problem || !token || unavailable || execution.busy) return
    const ok = await execution.submit({ action: 'save-allocation', accountId: account.id, manualUsdt: manual, monitorUsdt: monitor }, token)
    setToken('')
    setError(!ok)
    setMessage(ok ? 'Distribuição registrada na conta.' : '')
  }
  return <form onSubmit={save} className="exec-section live-allocation" aria-label="Distribuição do saldo live">
    <h3>Distribuição do saldo · USDT</h3>
    <BalanceReconciliation account={account} stale={execution.snapshotStale} />
    {allocation ? <dl className="settings-metrics">
      <div><dt>Manual disponível</dt><dd>{allocation.manualAvailableUsdt} USDT</dd></div>
      <div><dt>Monitor disponível</dt><dd>{allocation.monitorAvailableUsdt} USDT</dd></div>
    </dl> : <p>Defina o saldo manual e o saldo do Monitor antes de iniciar uma campanha live.</p>}
    <div className="ticket-pair">
      <label>Saldo para trades manuais<input required inputMode="decimal" autoComplete="off" value={manual} placeholder="0.00"
        onChange={(ev) => { setManual(ev.target.value.trim()); setMessage(''); setError(false) }} /></label>
      <label>Saldo para o Monitor<input required inputMode="decimal" autoComplete="off" value={monitor} placeholder="0.00"
        onChange={(ev) => { setMonitor(ev.target.value.trim()); setMessage(''); setError(false) }} /></label>
    </div>
    {problem && <p role="status">{problem}</p>}
    <label>Token de autorização local<input type="password" autoComplete="off" required value={token}
      onChange={(ev) => setToken(ev.target.value)} /></label>
    <button className="st-action st-action-accent" disabled={!token || !!problem || unavailable || execution.busy}>
      Salvar distribuição
    </button>
    {(message || error) && <p role="status">{message || execution.message || 'Falha ao salvar a distribuição.'}</p>}
  </form>
}
