import { useState, type FormEvent } from 'react'
import type { ExecutionFeed } from './useExecution'
import type { BingxEnvironment } from './contracts'

export function BingxAccount({ execution, environment }: { execution: ExecutionFeed; environment: BingxEnvironment }) {
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState('')
  const view = execution.view
  const beat = execution.status?.live?.workerHeartbeatMs
  const ready = !!beat && Math.abs(Date.now() - beat) < 15000 && !execution.status?.liveError && !execution.readError
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending || !ready) return
    const form = event.currentTarget
    const fields = new FormData(form)
    const body = JSON.stringify({ environment, alias: fields.get('alias'), apiKey: fields.get('key'), apiSecret: fields.get('secret') })
    form.reset()
    setPending(true)
    setNotice('Conferindo a conta na BingX…')
    try {
      const res = await fetch('/api/execution/accounts/bingx', {
        method: 'POST', cache: 'no-store', credentials: 'same-origin', redirect: 'error',
        headers: { 'Content-Type': 'application/json' }, body,
      })
      const result = await res.json()
      if (res.ok && /^bx[a-f0-9]{24}$/.test(result.accountId)) {
        execution.select('bingx', result.accountId, view)
        setNotice('Conta cadastrada em observação. Aguarde a primeira leitura.')
      } else {
        setNotice(result.error || 'Cadastro não confirmado. Atualize o painel antes de repetir.')
      }
    } catch {
      setNotice('Não foi possível confirmar a resposta. Atualize o painel antes de repetir.')
    } finally {
      setPending(false)
    }
  }
  return <>
    <p className="settings-connection" data-connected={ready} role="status">
      {ready ? 'Executor BingX ativo' : 'Aguardando o executor BingX'}
    </p>
    <details open={!execution.accounts.length}>
      <summary>Adicionar conta BingX</summary>
      <form autoComplete="off" onSubmit={submit} className="exec-section">
        <p className="account-message">BingX {environment === 'vst' ? 'VST · teste' : 'Mainnet · conta real'}. O cadastro consulta a conta e mantém a negociação desarmada.</p>
        <label>Apelido<input name="alias" required maxLength={64} autoComplete="off" /></label>
        <label>API key da BingX<input name="key" type="password" required maxLength={512} autoComplete="new-password" /></label>
        <label>API secret da BingX<input name="secret" type="password" required maxLength={512} autoComplete="new-password" /></label>
        <button className="st-action st-action-accent" disabled={!ready || pending || execution.busy}>
          {pending ? 'Conferindo…' : 'Verificar e cadastrar em observação'}
        </button>
      </form>
    </details>
    {notice && <p role="status" className="account-message">{notice}</p>}
    <p className="account-message">Para definir a alocação e autorizar uma campanha, abra <code>C:\ProgramData\Syfra\Token de execucao.lnk</code> no RDP. O token é separado da chave da corretora.</p>
  </>
}
