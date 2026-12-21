import { useEffect, useRef, useState } from 'react'
import { decimalText, units, validAmount } from './allocation'
import type { LiveAccount, ManualEntryDraft } from './contracts'
import { accountName, utcTime, venueName } from './presentation'
import type { ExecutionFeed } from './useExecution'

type AccountRef = Pick<LiveAccount, 'venue' | 'environment' | 'accountTag' | 'id'>
type EntryQuote = ManualEntryDraft & {
  accountId: string
  venue: LiveAccount['venue']
  environment: LiveAccount['environment']
  accountTag: string
  leverage: string
  quantity: string
  notionalUsdt: string
  reservedUsdt: string
  base: string
  bid: string
  ask: string
  asOfMs: number
}

const lifetime = 60_000
const expired = 'A cotação venceu. Atualize a revisão antes de confirmar.'

export function fillNotice(quote: Pick<EntryQuote, 'side' | 'timeInForce' | 'bid' | 'ask' | 'limitPrice'>) {
  if (!quote.timeInForce) return 'Market busca execução imediata. O preço e a margem final podem mudar até o fill.'
  if (quote.timeInForce === 'FOK') return 'A ordem deve executar por inteiro imediatamente ao preço limite ou melhor. Caso contrário, é cancelada.'
  if (quote.timeInForce === 'IOC') return 'A quantidade disponível executa de imediato. A corretora cancela o restante.'
  const buy = quote.side === 'long'
  const limit = units(quote.limitPrice)!
  if (buy ? limit >= units(quote.ask)! : limit <= units(quote.bid)!) {
    return buy
      ? 'Há oferta de venda dentro do seu limite. A compra pode executar assim que chegar à corretora.'
      : 'Há oferta de compra dentro do seu limite. A venda pode executar assim que chegar à corretora.'
  }
  return 'O saldo da ordem fica no livro ao preço limite até executar ou ser cancelado.'
}

export function validateEntryQuote(value: unknown, draft: ManualEntryDraft, account: AccountRef, now: number): EntryQuote {
  const q = value as Partial<EntryQuote> | null
  if (!q || !account.accountTag || q.accountTag !== account.accountTag || q.accountId !== account.id ||
    q.venue !== account.venue || q.environment !== account.environment || q.side !== draft.side ||
    q.symbol !== draft.symbol || q.base !== draft.symbol.slice(0, -4) || q.timeInForce !== draft.timeInForce ||
    !validAmount(q.leverage, 'order') || q.leverage.startsWith('0') ||
    q.orderType !== draft.orderType || (draft.orderType === 'market'
      ? q.limitPrice !== undefined || account.venue !== 'bingx'
      : !validAmount(q.limitPrice, 'order') || units(q.limitPrice) !== units(draft.limitPrice)) ||
    !validAmount(q.marginUsdt, 'order') || units(q.marginUsdt) !== units(draft.marginUsdt)) {
    throw new Error('Os dados da cotação divergem da ordem em revisão.')
  }
  for (const amount of [q.quantity, q.notionalUsdt, q.reservedUsdt, q.ask, q.bid]) {
    if (typeof amount !== 'string' || (units(amount) ?? 0n) <= 0n) throw new Error('Cotação incompleta para esta ordem.')
  }
  if ((units(q.reservedUsdt) ?? 0n) > units(draft.marginUsdt)! || units(q.ask)! < units(q.bid)!) {
    throw new Error('Os valores da cotação divergem da margem ou do livro de ofertas.')
  }
  if (typeof q.asOfMs !== 'number' || !Number.isSafeInteger(q.asOfMs) || now - q.asOfMs >= lifetime || q.asOfMs > now + 1000) {
    throw new Error(expired)
  }
  return q as EntryQuote
}

export function ManualEntryReview({ draft, account, execution, canOpen, onBack, onSubmitted }: {
  draft: ManualEntryDraft; account: LiveAccount; execution: ExecutionFeed; canOpen: boolean
  onBack: () => void; onSubmitted: () => void
}) {
  const [quote, setQuote] = useState<EntryQuote | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [submitFailed, setSubmitFailed] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const { id, accountTag, venue, environment } = account
  useEffect(() => { heading.current?.focus() }, [])
  useEffect(() => {
    const controller = new AbortController()
    let reviewing = true
    let expiry: ReturnType<typeof setTimeout>
    const timeout = setTimeout(() => controller.abort(), 30_000)
    const params = new URLSearchParams({ accountId: id })
    for (const [key, field] of Object.entries(draft)) params.set(key, field)
    async function load() {
      try {
        const response = await fetch('/api/execution/manual-quote?' + params, {
          signal: controller.signal, cache: 'no-store', credentials: 'same-origin',
        })
        const body = await response.json()
        if (!response.ok) throw new Error(typeof body?.error === 'string' ? body.error : 'Falha ao consultar a conta.')
        const next = validateEntryQuote(body, draft, { id, accountTag, venue, environment }, Date.now())
        if (!reviewing) return
        setQuote(next)
        expiry = setTimeout(() => { setQuote(null); setError(expired) },
          Math.max(0, next.asOfMs + lifetime - Date.now()))
      } catch (failure) {
        if (reviewing) {
          setQuote(null)
          setError(controller.signal.aborted ? 'A consulta da cotação excedeu o prazo.' :
            failure instanceof Error ? failure.message : 'Cotação indisponível.')
        }
      } finally {
        clearTimeout(timeout)
      }
    }
    void load()
    return () => { reviewing = false; controller.abort(); clearTimeout(timeout); clearTimeout(expiry) }
  }, [draft, revision, id, accountTag, venue, environment])

  async function confirm() {
    if (!quote || !canOpen || execution.busy) return
    if (Date.now() - quote.asOfMs >= lifetime) {
      setQuote(null); setError(expired)
      return
    }
    const ok = await execution.submitManual({ action: 'manual-open', accountId: id, ...draft, expectedLeverage: quote.leverage })
    if (ok) onSubmitted()
    else {
      setSubmitFailed(true)
      setQuote(null)
      setError('O envio não foi confirmado. Consulte Executions → Orders antes de uma nova revisão.')
    }
  }

  return <section className="manual-review" aria-label="Confirmação da ordem manual">
    <h3 ref={heading} tabIndex={-1}>{draft.side === 'long' ? 'Comprar' : 'Vender'} {draft.symbol} · {draft.orderType === 'market' ? 'Market' : 'limite ' + draft.timeInForce}</h3>
    <p>{accountName(account)} · {venueName(venue)} {environment}</p>
    <p>Margem máxima {draft.marginUsdt} USDT{draft.orderType !== 'market' && <> · Limite {draft.limitPrice} USDT por {draft.symbol.slice(0, -4)}</>}</p>
    {quote && <>
      <dl className="manual-quote-values">
        <div><dt>Alavancagem do lado</dt><dd>{quote.leverage}×</dd></div>
        <div><dt>Quantidade estimada</dt><dd>{decimalText(quote.quantity)} {quote.base}</dd></div>
        <div><dt>Valor nominal estimado</dt><dd>{decimalText(quote.notionalUsdt)} USDT</dd></div>
        <div><dt>Reserva com taxas</dt><dd>{decimalText(quote.reservedUsdt)} USDT</dd></div>
      </dl>
      <small>Bid {decimalText(quote.bid)} · Ask {decimalText(quote.ask)} USDT · {utcTime(quote.asOfMs)}</small>
      <p>{fillNotice(quote)}</p>
    </>}
    {!quote && <p role="status">{error || 'Consultando alavancagem, lote e livro na corretora…'}</p>}
    {submitFailed && execution.message && <p className="account-message error">{execution.message}</p>}
    {!canOpen && <p role="status">O estado da conta mudou. Revise a margem disponível.</p>}
    <div className="manual-buttons">
      <button type="button" className="st-action st-action-accent" disabled={!quote || !canOpen || execution.busy} onClick={confirm}>
        {draft.orderType === 'market' ? 'Confirmar entrada a mercado' : 'Confirmar envio da ' + draft.timeInForce}
      </button>
      {error && <button type="button" className="st-action" disabled={execution.busy} onClick={() => {
        setError(''); setSubmitFailed(false); setRevision((r) => r + 1)
      }}>Atualizar revisão</button>}
      <button type="button" className="st-action" disabled={execution.busy} onClick={onBack}>Voltar</button>
    </div>
  </section>
}
