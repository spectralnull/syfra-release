import { useEffect, useRef, useState } from 'react'
import { decimalText, units, validAmount } from './allocation'
import type { LiveAccount, ManualTicket } from './contracts'
import { accountName, utcTime, venueName } from './presentation'
import { currentPositionSnapshot, type ExecutionFeed } from './useExecution'

interface ChaseQuote {
  accountId: string
  accountTag: string
  venue: LiveAccount['venue']
  environment: LiveAccount['environment']
  ticketId: string
  symbol: string
  side: 'buy' | 'sell'
  clientId: string
  orderId: string
  previousPrice: string
  limitPrice: string
  remainingQty: string
  asOfMs: number
}
type ChaseIdentity = Pick<ChaseQuote, 'accountId' | 'accountTag' | 'venue' | 'environment' | 'ticketId' | 'side' | 'clientId' | 'symbol'> & {
  orderId: string | null; previousPrice: string; remainingUnits: bigint
}
const lifetime = 60_000
const expired = 'A cotação venceu. Atualize a revisão do Chase.'

export function canReviewChase(account: LiveAccount, action: ManualTicket['action'], execution: ExecutionFeed) {
  return Boolean(account.manualChaseSupported && account.connected && account.accountTag &&
    (!execution.liveStale || (action === 'close' && currentPositionSnapshot(account, execution))))
}

export function validateChaseQuote(value: unknown, expected: ChaseIdentity, now: number): ChaseQuote {
  const q = value as Partial<ChaseQuote> | null
  if (!q || q.venue !== expected.venue || !expected.accountTag || q.accountTag !== expected.accountTag ||
    q.accountId !== expected.accountId || q.environment !== expected.environment || q.ticketId !== expected.ticketId ||
    q.clientId !== expected.clientId || !q.orderId || typeof q.orderId !== 'string' ||
    (expected.orderId !== null && q.orderId !== expected.orderId) || q.side !== expected.side ||
    typeof q.symbol !== 'string' || q.symbol.replace('-', '') !== expected.symbol.replace('-', '') ||
    (units(q.previousPrice) ?? 0n) <= 0n || units(q.previousPrice) !== units(expected.previousPrice) ||
    !validAmount(q.remainingQty, 'order') || units(q.remainingQty) !== expected.remainingUnits ||
    !validAmount(q.limitPrice, 'order'))
    throw Error('A conta, a ordem ou a quantidade pendente mudou. Atualize a revisão.')
  if (typeof q.asOfMs !== 'number' || !Number.isSafeInteger(q.asOfMs) || q.asOfMs > now + 1000 || now - q.asOfMs >= lifetime)
    throw Error(expired)
  return q as ChaseQuote
}

export function ChaseOrder({ account, ticket, orderId, remainingUnits, execution, onBack, onConfirmed }: {
  account: LiveAccount; ticket: ManualTicket; orderId: string | null; remainingUnits: bigint; execution: ExecutionFeed
  onBack: () => void; onConfirmed: () => void
}) {
  const { id: accountId, accountTag, venue, environment } = account
  const { id: ticketId, clientId, limitPrice: previousPrice, symbol } = ticket
  const side = (ticket.side === 'long') === (ticket.action === 'open') ? 'buy' : 'sell'
  const [mode, setMode] = useState<'once' | 'continuous'>('once')
  const [bound, setBound] = useState('')
  const [quote, setQuote] = useState<ChaseQuote | null>(null)
  const [error, setError] = useState('')
  const [submitFailed, setSubmitFailed] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [])
  useEffect(() => {
    if (!clientId || !previousPrice || !accountTag) return
    const expected = { accountId, accountTag, venue, environment, ticketId, side,
      clientId, symbol, orderId, previousPrice, remainingUnits } as const
    const ctl = new AbortController()
    let mounted = true
    let expiry: ReturnType<typeof setTimeout>
    const timeout = setTimeout(() => ctl.abort(), 30_000)
    async function load() {
      try {
        const query = new URLSearchParams({ accountId, ticketId })
        const response = await fetch('/api/execution/manual-chase-quote?' + query, {
          credentials: 'same-origin', signal: ctl.signal, cache: 'no-store',
        })
        const body = await response.json()
        if (!response.ok) throw Error(typeof body?.error === 'string' ? body.error : 'Cotação Chase indisponível.')
        const next = validateChaseQuote(body, expected, Date.now())
        if (!mounted) return
        setQuote(next)
        expiry = setTimeout(() => { setQuote(null); setError(expired) }, next.asOfMs + lifetime - Date.now())
      } catch (exc) {
        if (mounted) setError(ctl.signal.aborted ? 'A consulta da cotação excedeu o prazo.' :
          exc instanceof Error ? exc.message : 'Cotação Chase indisponível.')
      } finally { clearTimeout(timeout) }
    }
    void load()
    return () => { mounted = false; ctl.abort(); clearTimeout(expiry); clearTimeout(timeout) }
  }, [accountId, accountTag, venue, environment, ticketId, clientId, symbol, side, orderId, previousPrice, remainingUnits, refresh])

  const price = units(quote?.limitPrice)
  const boundUnits = validAmount(bound, 'order') ? units(bound) : null
  const validBound = boundUnits !== null && price !== null && (side === 'buy' ? boundUnits >= price : boundUnits <= price)
  const atBest = price !== null && price === units(previousPrice)
  const eligible = canReviewChase(account, ticket.action, execution)
  const ready = eligible && quote && (mode === 'once' ? !atBest : validBound)
  async function confirm() {
    if (!ready || !quote || execution.busy) return
    if (Date.now() - quote.asOfMs >= lifetime) { setQuote(null); setError(expired); return }
    const ok = await execution.submitManual({ action: 'manual-chase', accountId, ticketId, expectedClientId: quote.clientId,
      limitPrice: quote.limitPrice, remainingQty: quote.remainingQty, quotedAtMs: quote.asOfMs, mode,
      boundPrice: mode === 'once' ? quote.limitPrice : bound })
    if (ok) onConfirmed()
    else { setQuote(null); setSubmitFailed(true); setError('Chase não confirmado. Confira a ordem antes de tentar novamente.') }
  }
  return <section className="order-cancel" aria-label="Revisão do Chase Order">
    <h3 tabIndex={-1} ref={heading}>Chase Order · {symbol} · {side === 'buy' ? 'Compra' : 'Venda'}{ticket.action === 'close' && ' · reduce-only'}</h3>
    <span>{accountName(account)} · {venueName(venue)} {environment}</span>
    {venue === 'bingx' && <span>O Chase cancela a Limit GTC e só repõe o saldo após confirmar o cancelamento e as execuções. A reposição pode falhar.</span>}
    <label>Modo do Chase<select value={mode} disabled={execution.busy}
      onChange={e => setMode(e.target.value === 'continuous' ? 'continuous' : 'once')}>
      <option value="once">Reposicionar uma vez</option><option value="continuous">Acompanhar continuamente</option>
    </select></label>
    {quote && <>
      <span>Preço atual {decimalText(previousPrice)} → {side === 'buy' ? 'melhor compra' : 'melhor venda'} {decimalText(quote.limitPrice)} USDT</span>
      <span>Quantidade pendente {decimalText(quote.remainingQty)} {symbol.replace(/-?USDT$/, '')} · {utcTime(quote.asOfMs)}</span>
      {mode === 'continuous' && <label>{side === 'buy' ? 'Preço máximo de compra' : 'Preço mínimo de venda'} · USDT
        <input inputMode="decimal" autoComplete="off" value={bound} placeholder={quote.limitPrice} required
          disabled={execution.busy} onChange={e => setBound(e.target.value.trim())} /></label>}
      {mode === 'continuous' && bound && !validBound && <span role="status">O limite precisa incluir o preço da cotação.</span>}
      {mode === 'once' && atBest && <span role="status">A ordem já está na melhor oferta desse lado.</span>}
      <span>{mode === 'once' ? 'O reajuste se aplica à quantidade ainda aberta.' :
        'Enquanto ativo, o executor acompanha a melhor oferta desse lado dentro do limite informado.'}</span>
    </>}
    {!quote && <span role="status">{error || 'Consultando a ordem e a melhor oferta…'}</span>}
    {submitFailed && execution.message && <span role="status">{execution.message}</span>}
    <div className="manual-buttons">
      <button className="st-action st-action-accent" type="button" disabled={!ready || execution.busy} onClick={confirm}>Confirmar Chase</button>
      <button className="st-action" type="button" disabled={execution.busy || (!quote && !error)} onClick={() => {
        setQuote(null); setError(''); setSubmitFailed(false); setRefresh(r => r + 1)
      }}>Atualizar cotação</button>
      <button className="st-action" type="button" disabled={execution.busy} onClick={onBack}>Voltar</button>
    </div>
  </section>
}
