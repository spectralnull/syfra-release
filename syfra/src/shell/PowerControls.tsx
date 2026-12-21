import { useEffect, useRef, useState } from 'react'
import { FiAlertTriangle, FiLoader, FiPower, FiRefreshCw } from 'react-icons/fi'
import { UtilityDialog } from './UtilityDialog'
import './power.css'

const endpoint = '/api/syfra/power'
const labels = { start: 'Ligar', stop: 'Desligar', restart: 'Reiniciar' }
const progress = { start: 'Ligando', stop: 'Desligando', restart: 'Reiniciando' }
const groups = { control: 'Supervisores', factory: 'Factory', monitor: 'Monitor', execution: 'Executores live',
  timer: 'Agendadores', catalog: 'Catálogo' }
type Action = keyof typeof labels
type Role = keyof typeof groups
type Snapshot = { on: boolean; revision: string; targets: Record<Role, number>; incomplete: boolean; jobs: number; services: number }
type Review = { action: Action; snapshot: Snapshot }
const offline = 'Não foi possível consultar os serviços do Syfra.'
const title = (action: Action) => labels[action] + ' Syfra'

export function isPowerSnapshot(value: unknown): value is Snapshot {
  const v = value as Snapshot
  const count = (n: number) => Number.isSafeInteger(n) && n >= 0
  return !!v && typeof v.on === 'boolean' && typeof v.incomplete === 'boolean' &&
    typeof v.revision === 'string' && /^[0-9a-f]{64}$/.test(v.revision) &&
    count(v.jobs) && count(v.services) && !!v.targets &&
    Object.keys(groups).every(k => count(v.targets[k as Role]))
}

async function request(review?: Review): Promise<Snapshot | null> {
  const response = await fetch(endpoint, {
    method: review ? 'POST' : 'GET', credentials: 'same-origin', cache: 'no-store',
    ...(review && { headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: review.action, revision: review.snapshot.revision, confirmed: true }) }),
  })
  const data = await response.json()
  if (!response.ok) throw Error(typeof data?.error === 'string' ? data.error : offline)
  if (!review && data?.busy === true) return null
  if (!isPowerSnapshot(data) || (review && data.on !== (review.action !== 'stop'))) throw Error(offline)
  return data
}

export function PowerConfirmation({ review, liveAccounts, onClose, onConfirm }: {
  review: Review; liveAccounts: number; onClose: () => void; onConfirm: () => void
}) {
  const { action, snapshot } = review
  const start = action === 'start'
  return <UtilityDialog className="power-dialog" title={title(action) + '?'}
    icon={action === 'restart' ? <FiRefreshCw /> : <FiPower />} onClose={onClose}>
    <div className="power-content">
      <p>{start ? 'Os serviços serão iniciados com as configurações salvas.' :
        action === 'stop' ? 'Os serviços de todas as contas serão desligados. O painel ficará aberto para religar o Syfra.' :
          'Os serviços de todas as contas serão desligados e iniciados novamente. As campanhas e o histórico serão preservados.'}</p>
      <dl aria-label="Serviços envolvidos">{(Object.keys(groups) as Role[]).map(role =>
        snapshot.targets[role] > 0 && <div key={role}><dt>{groups[role]}</dt><dd>{snapshot.targets[role]}</dd></div>)}</dl>
      {!start && snapshot.jobs > 0 && <p>Pesquisas e testes em andamento serão interrompidos ({snapshot.jobs}).
        Testes avulsos não serão repetidos. Pedidos pendentes podem ser retomados ao religar.</p>}
      {action !== 'stop' && <p>Campanhas pausadas continuarão pausadas. Nenhuma nova campanha será criada.</p>}
      {(snapshot.targets.execution > 0 || liveAccounts > 0) && <div className="power-warning">
        <FiAlertTriangle aria-hidden="true" />
        <div><strong>Execução live{liveAccounts > 0 && ' · ' + liveAccounts + ' conta(s) em gestão'}</strong>
          {!start && <p>A gestão local de posições e saídas será interrompida. Ordens e posições podem continuar abertas na corretora.</p>}
          {action !== 'stop' && <p>Os executores podem voltar a operar conforme as autorizações já gravadas.</p>}
        </div>
      </div>}
    </div>
    <div className="power-actions">
      <button type="button" onClick={onClose}>Cancelar</button>
      <button type="button" data-power={action} onClick={onConfirm}>{labels[action]} Syfra</button>
    </div>
  </UtilityDialog>
}

export function PowerControls({ liveAccounts }: { liveAccounts: number }) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [review, setReview] = useState<Review | null>(null)
  const [pending, setPending] = useState<Action | 'busy' | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [refresh, reload] = useState(0)
  const sending = useRef(false)
  const read = useRef(0)
  useEffect(() => {
    let timer: number
    let closed = false
    async function poll() {
      if (sending.current || closed) return
      const id = ++read.current
      let delay = 8000
      try {
        const current = await request()
        if (closed || id !== read.current) return
        setSnapshot(current)
        setPending(current ? null : 'busy')
        setError('')
        if (!current) delay = 1250
      } catch {
        if (closed || id !== read.current) return
        setSnapshot(null)
        setPending(null)
        setError(offline)
      }
      if (!closed) timer = window.setTimeout(poll, delay)
    }
    void poll()
    return () => { closed = true; window.clearTimeout(timer) }
  }, [refresh])
  useEffect(() => {
    if (!notice) return
    const timeout = window.setTimeout(() => setNotice(''), 6500)
    return () => window.clearTimeout(timeout)
  }, [notice])
  const action = snapshot?.on ? 'stop' : 'start'
  const disabled = !snapshot || !!pending
  const caption = pending ? (pending === 'busy' ? 'Atualizando serviços…' : progress[pending] + ' Syfra…') :
    error || (!snapshot ? 'Consultando serviços…' : title(action))
  function open(which: Action) {
    if (!snapshot || disabled) return
    setNotice('')
    setReview({ action: which, snapshot })
  }
  async function confirm() {
    if (!review || sending.current) return
    setReview(null)
    if (snapshot?.revision !== review.snapshot.revision || pending) {
      setNotice('Os serviços mudaram. Confira o estado e confirme novamente.')
      return
    }
    sending.current = true
    read.current++
    setPending(review.action)
    try {
      setSnapshot(await request(review))
      setNotice(review.action === 'stop' ? 'Syfra desligado.' :
        review.action === 'start' ? 'Syfra ligado.' : 'Serviços do Syfra reiniciados.')
    } catch (reason) {
      setSnapshot(null)
      setNotice(reason instanceof Error && !(reason instanceof SyntaxError || reason instanceof TypeError)
        ? reason.message : 'Não foi possível confirmar a operação. Confira o estado dos serviços.')
    } finally {
      sending.current = false
      setPending(null)
      reload(n => n + 1)
    }
  }
  return <>
    <button type="button" className="utility-trigger power-trigger" data-power={snapshot ? action : undefined}
      title={caption} aria-label={caption} aria-haspopup="dialog" disabled={disabled}
      aria-expanded={review?.action === action} onClick={() => open(action)}>
      {pending && pending !== 'restart' ? <FiLoader className="power-spin" /> : <FiPower size={17} />}
    </button>
    <button type="button" className="utility-trigger power-trigger" data-power="restart"
      aria-label="Reiniciar Syfra" aria-haspopup="dialog" aria-expanded={review?.action === 'restart'}
      title={error || 'Reiniciar os serviços do Syfra'} disabled={disabled || !snapshot?.on}
      onClick={() => open('restart')}>
      <FiRefreshCw size={16} className={pending === 'restart' ? 'power-spin' : ''} />
    </button>
    {(notice || pending || snapshot?.incomplete) && <div className="power-notice" role="status">
      {notice || (pending ? caption : 'Transição incompleta. Confira os serviços e tente novamente.')}
    </div>}
    {review && <PowerConfirmation review={review} liveAccounts={liveAccounts}
      onClose={() => setReview(null)} onConfirm={() => void confirm()} />}
  </>
}
