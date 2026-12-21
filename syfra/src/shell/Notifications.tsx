import { useEffect, useState } from 'react'
import { FaDiscord } from 'react-icons/fa'
import { FiArrowDownLeft, FiArrowUpRight, FiBell, FiCheck, FiSend, FiTrash2 } from 'react-icons/fi'
import { UtilityDialog } from './UtilityDialog'
import './notifications.css'

const labels = { paper: 'Paper', bybit: 'Bybit', bingx: 'BingX' }
type Venue = keyof typeof labels
const venues = Object.keys(labels) as Venue[]
const delivery = {
  sent: 'Último alerta entregue',
  retry: 'Falha no envio. Nova tentativa agendada.',
  failed: 'O Discord não confirmou a entrega. Verifique o webhook.',
  source: 'Falha ao consultar as posições. O Syfra tentará de novo.',
}
type Channel = {
  revision: number
  configured: boolean
  open: boolean
  close: boolean
  status: keyof typeof delivery | null
  last: number | null
}
type Channels = Record<Venue, Channel>
type Draft = { webhook: string | null; open: boolean; close: boolean }
const unavailable = 'Não foi possível consultar as notificações. Reabra o sino para tentar de novo.'

async function request(command?: object): Promise<Channels> {
  const response = await fetch('/api/syfra/notifications', {
    credentials: 'same-origin', cache: 'no-store',
    ...(command && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(command) }),
  })
  const data = await response.json()
  if (!response.ok) throw Error(typeof data?.error === 'string' ? data.error : unavailable)
  for (const venue of venues) {
    const c = data?.[venue]
    if (!c || !Number.isSafeInteger(c.revision) || typeof c.configured !== 'boolean' ||
        typeof c.open !== 'boolean' || typeof c.close !== 'boolean' ||
        !(c.status === null || Object.hasOwn(delivery, c.status))) throw Error(unavailable)
  }
  return data
}

export function Notifications({ initialVenue, onClose }: { initialVenue: Venue; onClose: () => void }) {
  const [venue, select] = useState(initialVenue)
  const [saved, setSaved] = useState<Channels>()
  const [drafts, setDrafts] = useState<Partial<Record<Venue, Draft>>>({})
  const [busy, setBusy] = useState<'test' | 'save' | null>(null)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    let closed = false
    void request().then(data => { if (!closed) setSaved(data) })
      .catch(() => { if (!closed) setError(unavailable) })
    return () => { closed = true }
  }, [])

  const current = saved?.[venue]
  const form = drafts[venue] ?? { webhook: '', open: !!current?.open, close: !!current?.close }
  const removing = form.webhook === null
  const changed = form.webhook !== '' || form.open !== current?.open || form.close !== current?.close
  const missing = !current?.configured && !form.webhook?.trim() && (form.open || form.close)
  function clearFeedback() {
    setMessage('')
    setError('')
  }
  function edit(changes: Partial<Draft>) {
    clearFeedback()
    setDrafts({ ...drafts, [venue]: { ...form, ...changes } })
  }
  async function submit(action: 'save' | 'test') {
    if (!current || busy) return
    setBusy(action)
    clearFeedback()
    try {
      const result = await request({ action, venue, revision: current.revision,
        ...(action === 'save' && { ...form, webhook: form.webhook?.trim() ?? null }) })
      // A draft for another venue must keep the revision it was edited against.
      setSaved(previous => previous && { ...previous, [venue]: result[venue] })
      setDrafts({ ...drafts, [venue]: undefined })
      setMessage(action === 'test' ? 'O Discord confirmou o teste.' : 'Configuração de ' + labels[venue] + ' salva.')
    } catch (reason) {
      setError(reason instanceof Error && !(reason instanceof SyntaxError || reason instanceof TypeError)
        ? reason.message : unavailable)
    } finally {
      setBusy(null)
    }
  }
  return <UtilityDialog className="notifications-dialog" title="Notificações" icon={<FiBell />} onClose={onClose}>
    <div className="notifications-body">
      <h2><FaDiscord aria-hidden="true" /> Discord</h2>
      <p>Use um webhook por destino. O canal verá ativo, estratégia, entrada, quantidade, margem e alavancagem.
        No fechamento, também verá a saída e o PnL líquido.</p>
      {saved && current && <>
        <div className="notifications-venues" role="group" aria-label="Destino de execução">
          {venues.map(key => <button type="button" key={key} aria-pressed={venue === key}
            disabled={!!busy} onClick={() => { select(key); clearFeedback() }}>
            {labels[key]}
            {(saved[key].open || saved[key].close) && <span title="Alertas ativos" />}
          </button>)}
        </div>
        <p>{venue === 'paper' ? 'Todas as carteiras simuladas.' :
          'Todas as contas ' + labels[venue] + ', incluindo ' + (venue === 'bybit' ? 'Testnet.' : 'VST.')}</p>
        <form key={venue} onSubmit={event => { event.preventDefault(); void submit('save') }}>
          <fieldset disabled={!!busy}>
            <div className="notifications-label">
              <label htmlFor="discord-hook">Webhook do Discord</label>
              {current.configured && <button type="button" onClick={() => removing ?
                edit({ webhook: '', open: current.open, close: current.close }) :
                edit({ webhook: null, open: false, close: false })}>
                {!removing && <FiTrash2 aria-hidden="true" />}{removing ? 'Desfazer' : 'Remover'}
              </button>}
            </div>
            {removing ? <p>Ao salvar, o webhook será removido e os alertas serão desligados.</p> :
              <input id="discord-hook" type="password" autoComplete="new-password" spellCheck={false}
                maxLength={512} value={form.webhook ?? ''} onChange={event => edit({ webhook: event.target.value })}
                placeholder={current.configured ? 'Webhook salvo · cole outro aqui' : 'https://discord.com/api/webhooks/…'} />}
            {(['open', 'close'] as const).map(kind =>
              <label key={kind} className="notifications-event">
                {kind === 'open' ? <FiArrowUpRight aria-hidden="true" /> : <FiArrowDownLeft aria-hidden="true" />}
                {kind === 'open' ? 'Abertura de posição' : 'Fechamento de posição'}
                <input type="checkbox" role="switch" checked={form[kind]} disabled={removing}
                  onChange={event => edit({ [kind]: event.target.checked })} />
              </label>)}
            <div className="notifications-feedback">
              {error ? <p role="alert">{error}</p> :
                <p role="status">{message || (missing ? 'Informe o webhook para ativar os alertas.' :
                  changed ? 'Alterações ainda não salvas.' : current.status ?
                    delivery[current.status] + (current.last && current.status !== 'source' ?
                      ' · ' + new Date(current.last).toLocaleString('pt-BR') : '') :
                    current.open || current.close ? 'Aguardando novas posições ou fechamentos.' : 'Alertas desligados.')}</p>}
            </div>
            <div className="notifications-actions">
              <button type="button" disabled={!current.configured || changed} onClick={() => void submit('test')}
                title="Envia uma mensagem de teste pelo webhook salvo">
                <FiSend aria-hidden="true" /> {busy === 'test' ? 'Enviando…' : 'Enviar teste'}
              </button>
              <button type="submit" disabled={!changed || missing}>
                <FiCheck aria-hidden="true" /> {busy === 'save' ? 'Salvando…' : 'Salvar'}
              </button>
            </div>
          </fieldset>
        </form>
      </>}
      {!saved && (error ? <p role="alert">{error}</p> : <p role="status">Carregando…</p>)}
    </div>
  </UtilityDialog>
}
