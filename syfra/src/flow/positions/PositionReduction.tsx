import { useEffect, useRef, useState, type FormEvent } from 'react'
import { decimalText, units, validAmount } from '../../execution/allocation'
import { OrderFields } from '../../execution/OrderFields'
import type { ExecutionAction, LiveAccount, LimitValidity } from '../../execution/contracts'
import { accountName, venueName } from '../../execution/presentation'
import type { ExecutionFeed } from '../../execution/useExecution'

type CloseCommand = Extract<ExecutionAction, { action: 'manual-close' }>

export function PositionReduction({ symbol, side, available, positionRef, legacyEntryId, account, execution, ready }: {
  symbol: string; side: 'long' | 'short'; available: string; positionRef?: string; legacyEntryId?: string
  account: LiveAccount; execution: ExecutionFeed; ready: boolean
}) {
  const [amount, setAmount] = useState<string | null>(null)
  const [type, setType] = useState<'market' | 'limit'>('market')
  const extended = account.venue === 'bingx' && account.bingxOrderTypes === true
  const [validity, setValidity] = useState<LimitValidity>('GTC')
  const [price, setPrice] = useState('')
  const [review, setReview] = useState<CloseCommand | null>(null)
  const summary = useRef<HTMLElement>(null)
  useEffect(() => { if (review) summary.current?.focus() }, [review])
  const [result, setResult] = useState<'sent' | 'error' | null>(null)
  const quantity = review?.quantity ?? amount ?? decimalText(available) ?? ''
  const requested = validAmount(quantity, 'order') ? units(quantity) ?? 0n : 0n
  const valid = ready && requested > 0n && requested <= (units(available) ?? 0n)
    && (type === 'market' || (validAmount(price, 'order') && (extended || validity === 'GTC')))
    && (!review || !('positionRef' in review) || review.positionRef === positionRef)
  const base = symbol.replace(/-?USDT$/, '')
  const full = requested === units(available)
  const closing = side === 'short' ? 'Comprar' : 'Vender'

  function back() {
    setReview(null)
    setResult(null)
  }

  function prepare(event: FormEvent) {
    event.preventDefault()
    if (review || !valid || execution.busy) return
    const common = { action: 'manual-close', accountId: account.id, quantity } as const
    if (positionRef) {
      setReview(type === 'market' ? { ...common, positionRef, orderType: 'market' }
        : { ...common, positionRef, orderType: 'limit', limitPrice: price, ...(extended ? { timeInForce: validity } : {}) })
    } else if (legacyEntryId && type === 'market') {
      setReview({ ...common, entryId: legacyEntryId })
    }
    setResult(null)
  }

  async function confirm() {
    if (!review || !valid || execution.busy) return
    const ok = await execution.submitManual(review)
    if (ok) {
      setReview(null)
      setAmount(null)
    }
    setResult(ok ? 'sent' : 'error')
  }

  return <details className="pos-extra" onToggle={event => { if (!event.currentTarget.open) back() }}>
    <summary>{positionRef ? 'Fechar posição' : 'Reduzir posição'}</summary>
    <form className="pos-reduction" onSubmit={prepare} aria-label="Fechamento da posição selecionada">
      {review ? <>
        <strong tabIndex={-1} ref={summary}>{symbol} · {side.toUpperCase()} · {full ? 'Fechamento total' : 'Redução parcial'}</strong>
        <span>{accountName(account)} · {venueName(account.venue)} {account.environment}</span>
        <span>{closing} {quantity} {base} · {type === 'limit' ? 'limite ' + validity + ' a ' + price + ' USDT' : 'a mercado'} · reduce-only</span>
        {!valid && <span role="status">A posição mudou ou aguarda conciliação. Revise a quantidade.</span>}
      </> : <>
        {positionRef && extended && <OrderFields closing type={type} setType={setType}
          validity={validity} setValidity={setValidity} />}
        {positionRef && !extended && <label>Tipo de fechamento<select value={type}
          onChange={event => setType(event.target.value === 'limit' ? 'limit' : 'market')}>
          <option value="market">Mercado</option><option value="limit">Limite · GTC</option>
        </select></label>}
        <label>Quantidade · {base}<input inputMode="decimal" aria-label={'Quantidade a fechar de ' + symbol}
          value={quantity} autoComplete="off" onChange={event => setAmount(event.target.value.trim())} /></label>
        {type === 'limit' && <label>Preço limite · USDT por {base}<input required inputMode="decimal" autoComplete="off"
          value={price} onChange={event => setPrice(event.target.value.trim())} /></label>}
      </>}
      <div className="manual-buttons">
        {review
          ? <button key="confirm" type="button" className="st-action" disabled={!valid || execution.busy} onClick={confirm}>
              {type === 'limit' ? 'Confirmar fechamento limite' : 'Confirmar redução a mercado'}
            </button>
          : <button key="review" type="submit" className="st-action" disabled={!valid || execution.busy}>
              {positionRef ? 'Revisar fechamento' : 'Revisar redução'}
            </button>}
        {review && <button type="button" className="st-action" disabled={execution.busy} onClick={back}>Voltar</button>}
      </div>
      {result && <span role="status">{result === 'sent' ? 'Solicitação registrada em Executions → Orders.'
        : execution.message || 'O executor não confirmou o fechamento.'}</span>}
    </form>
  </details>
}
