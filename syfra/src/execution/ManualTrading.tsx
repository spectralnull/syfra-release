import { useState, type FormEvent } from 'react'
import { FiArrowDownRight, FiArrowUpRight } from 'react-icons/fi'
import type { LimitValidity, LiveAccount, ManualEntryDraft } from './contracts'
import { manualContract, units, validAmount } from './allocation'
import { BalanceReconciliation } from './BalanceReconciliation'
import { OrderFields, ValidityField } from './OrderFields'
import { ManualEntryReview } from './ManualEntryReview'
import type { ExecutionFeed } from './useExecution'
import { entryHoldMessage } from './presentation'
import './manualTrading.css'

function AccountTicket({ account, execution, onOrders }: {
  account: LiveAccount; execution: ExecutionFeed; onOrders: () => void
}) {
  const [side, setSide] = useState<'long' | 'short'>('long')
  const [symbol, setSymbol] = useState('')
  const [value, setValue] = useState('')
  const [limit, setLimit] = useState('')
  const [type, setType] = useState<'market' | 'limit'>('limit')
  const extended = account.venue === 'bingx' && account.bingxOrderTypes === true
  const [validity, setValidity] = useState<LimitValidity>('GTC')
  const [entry, setEntry] = useState<ManualEntryDraft | null>(null)
  const [submitted, setSubmitted] = useState(false)
  const allocation = account.allocation
  const allocationLeft = units(allocation?.manualAvailableUsdt) ?? 0n
  const amount = validAmount(value, 'order') ? units(value) ?? 0n : 0n
  const limitValue = validAmount(limit, 'order') ? units(limit) ?? 0n : 0n
  const contract = symbol.trim().toUpperCase()
  const validSymbol = manualContract.test(contract)
  const base = validSymbol ? contract.replace(/-?USDT$/, '') : 'unidade'
  const ready = account.connected && account.manualTicketSupported === true && !execution.liveStale
  const entrySupported = account.manualGtcSupported === true
  const canOpen = ready && entrySupported && allocationLeft >= amount && amount > 0n && validSymbol &&
    (type === 'market' ? extended : limitValue > 0n && (validity !== 'FOK' || extended))
  function prepareEntry(event: FormEvent) {
    event.preventDefault()
    if (!canOpen || execution.busy) return
    setSubmitted(false)
    const terms = { symbol: contract.replace('-', ''), side, marginUsdt: value }
    setEntry(type === 'market' ? { ...terms, orderType: 'market' } : { ...terms, limitPrice: limit, timeInForce: validity })
  }
  return <div className="manual-desk">
    <dl className="manual-balances">
      <div><dt>Manual disponível</dt><dd>{allocation?.manualAvailableUsdt ?? '—'} <small>USDT</small></dd></div>
      <div><dt>Manual comprometido</dt><dd>{allocation?.manualUsedUsdt ?? '—'} <small>USDT</small></dd></div>
    </dl>
    <BalanceReconciliation account={account} stale={execution.snapshotStale} />
    {entry ? <ManualEntryReview draft={entry} account={account} execution={execution} canOpen={canOpen}
      onBack={() => setEntry(null)} onSubmitted={() => { setValue(''); setEntry(null); setType('limit'); setValidity('GTC'); setSubmitted(true) }} />
      : <form className="manual-entry" onSubmit={prepareEntry}>
        <h3>{extended ? 'Nova ordem' : 'Nova ordem limite'}</h3>
        <div className="manual-sides" role="group" aria-label="Lado da posição">
          <button type="button" data-side="long" aria-pressed={side === 'long'} onClick={() => setSide('long')}><FiArrowUpRight /> Long</button>
          <button type="button" data-side="short" aria-pressed={side === 'short'} onClick={() => setSide('short')}><FiArrowDownRight /> Short</button>
        </div>
        <div className={extended ? undefined : 'ticket-pair'}>
          <label>Contrato USDT<input value={symbol} required maxLength={37} autoCapitalize="characters" autoComplete="off"
            placeholder="BTCUSDT" onChange={(ev) => setSymbol(ev.target.value.toUpperCase())} /></label>
          {!extended && <ValidityField value={validity} onChange={setValidity} fok={false} />}
        </div>
        {extended && <div className="ticket-pair">
          <OrderFields type={type} setType={setType} validity={validity} setValidity={setValidity} />
        </div>}
        {!extended && account.venue === 'bingx' && <small>Market e FOK exigem o executor BingX atualizado.</small>}
        <div className="ticket-pair">
          <label>Margem máxima · USDT<input required inputMode="decimal" autoComplete="off" placeholder="0.00"
            value={value} onChange={(ev) => setValue(ev.target.value.trim())} /></label>
          {type === 'limit' && <label>Preço limite · USDT por {base}<input required inputMode="decimal" autoComplete="off" placeholder="0.00"
            value={limit} onChange={(ev) => setLimit(ev.target.value.trim())} /></label>}
        </div>
        {!account.connected || !allocation || !ready || !entrySupported || amount > allocationLeft || allocationLeft === 0n ?
          <p role="status">{!account.connected ? 'Conecte a conta em Settings.' :
            !allocation ? 'Defina a distribuição do saldo em Settings para enviar ordens.' :
            !ready ? entryHoldMessage(account) || 'Aguardando executor e conciliação da conta.' :
            !entrySupported ? 'O executor desta conta ainda não confirmou suporte a entradas por margem.' :
            amount > allocationLeft ? 'O valor excede o saldo manual disponível.' : 'Saldo manual disponível zerado.'}</p> : null}
        <button className="st-action st-action-accent" disabled={!canOpen || execution.busy}>Revisar ordem</button>
      </form>}
    {submitted && <p className="manual-result" role="status">
      Solicitação registrada. <button className="st-action" type="button" onClick={onOrders}>Ver ordens</button>
    </p>}
  </div>
}

export function ManualTrading({ execution, onOrders }: { execution: ExecutionFeed; onOrders: () => void }) {
  const account = execution.account
  if (execution.view.venue === 'paper' || !account) return <div className="manual-desk">
    <p>Selecione sua conta live Bybit ou BingX nas configurações de execução.</p>
  </div>
  return <AccountTicket key={[account.venue, account.environment, account.id, account.accountTag, account.bingxOrderTypes].join('/')}
    account={account} execution={execution} onOrders={onOrders} />
}
