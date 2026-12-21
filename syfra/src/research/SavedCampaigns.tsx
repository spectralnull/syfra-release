import { useEffect, useRef, useState } from 'react'
import { FiDownload, FiEdit2, FiTrash2 } from 'react-icons/fi'
import { useCampaignScope } from './campaignScope'
import { campaignFunds } from '../execution/allocation'
import { campaignCatalog, downloadCampaign } from './campaignCatalog'
import type { SavedCampaign } from './contract'
import { marketTitle, stockFilter, stockVenue } from './stockUniverse'
import { describeTarget, targetAccount } from './target'
import type { ResearchSession } from './useResearch'
import { DatabankPanel } from './DatabankPanel'

export function SavedCampaigns({ session }: { session: ResearchSession }) {
  const [workspace, setWorkspace] = useState<'campaigns' | 'databank'>('campaigns')
  return <>
    <div className="saved-campaign-tools databank-tabs" role="group" aria-label="Biblioteca de pesquisa">
      <button type="button" aria-pressed={workspace === 'campaigns'} onClick={() => setWorkspace('campaigns')}>Campanhas do syfra</button>
      <button type="button" aria-pressed={workspace === 'databank'} onClick={() => setWorkspace('databank')}>Databank · .alg</button>
    </div>
    {workspace === 'databank' ? <DatabankPanel /> : <CampaignList session={session} />}
  </>
}

function CampaignList({ session }: { session: ResearchSession }) {
  const scope = useCampaignScope()
  const [items, setItems] = useState<SavedCampaign[] | null>(null)
  const [selection, setSelection] = useState('')
  const [form, setForm] = useState<'rename' | 'delete' | null>(null)
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const operation = useRef<AbortController | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    setItems(null)
    setError('')
    campaignCatalog(controller.signal, undefined, scope).then((campaigns) => {
      if (controller.signal.aborted) return
      setItems(campaigns)
      setSelection((previous) => campaigns.some(c => c.sourceId === previous) ? previous : campaigns[0]?.sourceId ?? '')
    }).catch(() => {
      if (!controller.signal.aborted) setError('Não foi possível ler as campanhas salvas.')
    })
    return () => controller.abort()
  }, [attempt, scope])
  useEffect(() => () => operation.current?.abort(), [])

  const chosen = items?.find(item => item.sourceId === selection)
  function dismiss() {
    setForm(null)
    setError('')
    setNotice('')
  }
  async function manage(action: 'rename' | 'delete' | 'export') {
    if (!items || !chosen || operation.current || (action === 'delete' && chosen.active)) return
    const controller = new AbortController()
    operation.current = controller
    setBusy(true)
    setNotice('')
    setError('')
    try {
      if (action === 'export') {
        await downloadCampaign(chosen, controller.signal, scope)
        setNotice('Download iniciado.')
      } else {
        const next = await campaignCatalog(controller.signal, action === 'rename'
          ? { action, sourceId: chosen.sourceId, name: name.trim() }
          : { action, sourceId: chosen.sourceId }, scope)
        if (controller.signal.aborted) return
        setItems(next)
        if (!next.some(item => item.sourceId === selection))
          setSelection(next[Math.min(items.indexOf(chosen), next.length - 1)]?.sourceId ?? '')
        setForm(null)
        setNotice(action === 'rename' ? 'Campanha renomeada.' : 'Campanha excluída da lista.')
      }
    } catch (e) {
      if (!controller.signal.aborted)
        setError(e instanceof Error ? e.message : 'Não foi possível concluir a ação.')
    } finally {
      operation.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  if (!items) return error
    ? <p role="alert">{error} <button type="button" className="worker-link" onClick={() => setAttempt(attempt + 1)}>Tentar novamente</button></p>
    : <p role="status">Lendo campanhas…</p>
  if (!chosen) return <div role="status">{notice && <p>{notice}</p>}Nenhuma campanha salva.</div>
  const imported = chosen.imported
  const stocks = chosen.stockUniverse
  const missingWallet = imported && (!chosen.target.accountId || chosen.target.accountId !== session.selectedTarget.accountId ||
    imported.cashUsdt === null || Number(imported.cashUsdt) <= 0)
  const missingAllocation = chosen.target.venue !== 'paper' && !campaignFunds(targetAccount(chosen.target, session.execution))
  return (
    <div className="saved-campaigns" aria-busy={busy}>
      <label>Campanha
        <select value={selection} disabled={busy} onChange={e => { dismiss(); setSelection(e.target.value) }}>
          {items.map(item => <option key={item.sourceId} value={item.sourceId}>
            {item.name && `${item.name} · `}{item.periodEnd} · {item.days}d · {item.target.venue} · {(item.campaignId ?? item.sourceId).slice(-10)}
            {item.stockUniverse && ' · ' + marketTitle[item.stockUniverse.marketClass ?? 'stock'] +
              ' · ' + stockVenue[item.stockUniverse.source] + ' → ' + stockVenue[item.stockUniverse.destination]}
            {item.target.venue === 'bingx' && (item.bingxEntrySpreadCapBps == null
              ? ' · spread informativo' : ` · spread ≤ ${item.bingxEntrySpreadCapBps} bps`)}
            {item.bybitEntrySpreadCapBps != null && ` · spread ≤ ${item.bybitEntrySpreadCapBps} bps`}
            {item.bingxEntryMode === 'limit_gtc' && ' · limite GTC'}
            {item.bingxEntryMode === 'fok' && ' · limite FOK'}
            {item.bingxEntryMode === 'passive_gtc_chase' && ' · GTC passiva + Chase'}
            {(item.bybitEntryMode === 'market' || item.bingxEntryMode === 'market') && ' · entrada a mercado'}
            {item.bingxExitMode === 'gtc_chase' && ' · alvo 3R GTC com Chase contínuo'}
            {item.positionSizing === 'margin_per_slot' && (item.marginPerSlotUsdt
              ? ` · ${item.marginPerSlotUsdt} USDT de margem por posição` : ' · margem por vaga')}
            {item.useVenueLeverage && ' · alavancagem vigente na conta'}
            {item.maxLeverage && item.target.venue !== 'paper' &&
              (item.exactLeverage ? ` · ${item.maxLeverage}× exigidos` : ` · até ${item.maxLeverage}×`)}
            {item.active && ' · ativa'}
          </option>)}
        </select>
      </label>
      <div className="saved-campaign-tools" role="group" aria-label="Gerenciar campanha selecionada">
        <button type="button" className="st-action" disabled={busy || form === 'rename'} onClick={() => {
          dismiss(); setName(chosen.name ?? ''); setForm('rename')
        }}><FiEdit2 />Renomear</button>
        <button type="button" className="st-action" disabled={busy} onClick={() => { dismiss(); void manage('export') }}>
          <FiDownload />Exportar campanha (.json)
        </button>
        <button type="button" className="st-action" disabled={busy || chosen.active || form === 'delete'}
          title={chosen.active ? 'A campanha ativa está em uso.' : undefined}
          onClick={() => { dismiss(); setForm('delete') }}><FiTrash2 />Excluir</button>
      </div>
      {form === 'rename' && <form className="saved-campaign-edit" onSubmit={e => { e.preventDefault(); void manage('rename') }}>
        <label>Nome da campanha
          <input value={name} onChange={e => setName(e.target.value)} autoFocus required maxLength={80} disabled={busy} />
        </label>
        <div className="research-editor-buttons">
          <button type="submit" className="st-action st-action-accent" disabled={!name.trim() || busy}>Salvar nome</button>
          <button type="button" className="st-action" disabled={busy} onClick={dismiss}>Cancelar</button>
        </div>
      </form>}
      {form === 'delete' && <div className="saved-campaign-edit">
        <p>Excluir <strong>{chosen.name || chosen.campaignId || chosen.sourceId}</strong> das campanhas salvas? O histórico e os resultados permanecem disponíveis.</p>
        <div className="research-editor-buttons">
          <button type="button" className="st-action saved-delete" disabled={busy || chosen.active} onClick={() => void manage('delete')}>Confirmar exclusão</button>
          <button type="button" className="st-action" disabled={busy} onClick={dismiss}>Cancelar</button>
        </div>
      </div>}
      {error && <p className="research-notice" role="alert">{error}{' '}
        <button type="button" className="worker-link" onClick={() => { dismiss(); setAttempt(attempt + 1) }}>Atualizar lista</button>
      </p>}
      {notice && <p role="status">{notice}</p>}
      <p>{chosen.title}</p>
      <dl className="account-balance">
        <div><dt>Campanha</dt><dd>{chosen.campaignId ?? 'Perfil aceito'}</dd></div>
        <div><dt>{imported ? 'Destino' : 'Destino original'}</dt><dd>{describeTarget(chosen.target, session.execution)}</dd></div>
        <div><dt>Factory</dt><dd>{chosen.days} dias · {chosen.cores} núcleos</dd></div>
        {stocks && <>
          <div><dt>{marketTitle[stocks.marketClass ?? 'stock']}</dt><dd>{stockVenue[stocks.source]} → {stockVenue[stocks.destination]} · {stocks.environment}</dd></div>
          <div><dt>Universo</dt><dd>{stockFilter[stocks.filter]} · {stocks.symbols.length} contratos</dd></div>
          {Object.entries(stocks.aliases ?? {}).map(([alias, native]) =>
            <div key={alias}><dt>{alias}</dt><dd>{native}</dd></div>)}
          <div><dt>Revisão da seleção</dt><dd>{stocks.revision?.slice(0, 16)}</dd></div>
        </>}
        {imported ? <div><dt>Saldo Paper</dt><dd>{imported.cashUsdt === null ? 'Indisponível' :
          Number(imported.cashUsdt).toLocaleString('pt-BR', { maximumFractionDigits: 8 }) + ' USDT'}</dd></div> :
        <div><dt>Aprovação OOS</dt><dd>PF &gt; {chosen.minProfitFactor} · DD {chosen.strictDrawdown ? '<' : '≤'} {chosen.maxDrawdown}%</dd></div>}
      </dl>
      {imported ? <small>O Monitor usará os {imported.setups} setups validados pelo Factory com
        {imported.sizing === 'original' ? ' os lotes originais' : ' dimensionamento proporcional'} na carteira selecionada.</small> :
      <small>A seleção substitui a pesquisa atual e retoma os checkpoints do período salvo.
        {chosen.target.venue !== 'paper' && ' A abertura de ordens exige autorização para o novo recibo.'}</small>}
      {missingWallet && <p role="alert">Selecione uma carteira Paper com saldo e atualize a lista.{' '}
        <button type="button" className="worker-link" onClick={() => setAttempt(attempt + 1)}>Atualizar lista</button></p>}
      {missingAllocation && <p>Defina o saldo do Monitor para esta conta em Settings antes de iniciar.</p>}
      <button type="button" className="st-action st-action-accent" disabled={busy || !!form || !!session.blocked || session.sending || !!missingWallet || missingAllocation}
        onClick={() => session.startSaved(chosen)}>Iniciar campanha selecionada</button>
    </div>
  )
}
