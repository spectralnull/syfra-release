import { useEffect, useMemo, useRef } from 'react'
import { FiCopy, FiGrid, FiMaximize } from 'react-icons/fi'
import { CampaignRequestContext, campaignFetch } from '@syfra/research/campaignScope'
import { FlowWindows, useFlowLayout } from '@syfra/flow/FlowWindows'
import { flowTools } from '@syfra/flow/tools'
import { Positions } from '@syfra/flow/positions/Positions'
import { usePositionMonitor } from '@syfra/flow/positions/usePositionMonitor'
import type { PositionNodeSource } from '@syfra/flow/positions/visual/fieldRenderer'
import { WalletPane } from '@syfra/flow/wallet/WalletPane'
import { SignalTape } from '@syfra/flow/signals/SignalTape'
import { FlowPanel } from '@syfra/execution/FlowPanel'
import { useExecution, type ExecutionView } from '@syfra/execution/useExecution'
import { readExecutionStatus } from '@syfra/execution/readStatus'
import { usePaperPortfolio } from '@syfra/strategies/data/usePaperPortfolio'
import { projectPaperWallet } from '@syfra/flow/wallet/telemetry'
import { normalizePortfolio } from '@syfra/strategies/data/portfolio'
import '@syfra/workspace/windows.css'

type Props = {
  scope: string
  request: typeof campaignFetch
  campaignId: string | null
  walletId: string | null
  onActions: () => void
}

export function FlowBrand() {
  return <span className="brand"><img src="/Silver%20serpent%20emblem%20on%20transparent%20background.png" alt="syfra"/></span>
}

export function OperatorFlow({scope, request, walletId, campaignId, onActions}: Props) {
  const session = useMemo(() => {
    const [venue, environment, id] = scope.split('/')
    if (venue !== 'paper' && venue !== 'bybit' && venue !== 'bingx') throw Error('Destino inválido.')
    const view: ExecutionView = { venue, accountId: id || '' }
    const read: typeof readExecutionStatus = async (withPaper, signal, retry) => {
      const snapshot = await readExecutionStatus(withPaper, signal, retry, (path, init) =>
        request(scope, path, init))
      if (snapshot.live?.accounts.some(a => a.venue !== venue || a.id !== id || a.environment !== environment))
        throw Error('A leitura de execução pertence a outra conta.')
      return snapshot
    }
    return {view, read}
  }, [scope, request])
  const isPaper = session.view.venue === 'paper'
  const execution = useExecution(session)
  const {poll} = execution
  useEffect(() => {
    if (!isPaper) return poll(false)
  }, [poll, isPaper])
  const feed = usePaperPortfolio(request, normalizePortfolio, isPaper)
  // A controller and a portfolio can be polled on opposite sides of a wallet switch.
  const paper = walletId && feed.portfolio && walletId !== feed.portfolio.walletId
    ? { portfolio: null, error: 'Aguardando a carteira selecionada.', loading: false } : feed
  const positions = usePositionMonitor(execution, paper)
  const portfolio = paper.portfolio
  const telemetry = useMemo(() => isPaper ? projectPaperWallet(portfolio) : undefined, [portfolio, isPaper])
  const nodes = useRef<PositionNodeSource['current']>(null)
  const layout = useFlowLayout(true)
  const {focus, active} = layout.state
  const menu = useRef<HTMLDetailsElement>(null)
  const account = isPaper ? 'Paper · ' + (walletId || portfolio?.walletId || '…') : scope.split('/').join(' · ')
  return <CampaignRequestContext.Provider value={request}>
    <nav className="operator-toolbar" aria-label="Workspace">
      <FlowBrand/>
      <button type="button" className="operator-tab" onClick={onActions}>Actions</button>
      <strong className="operator-tab current">3:flow</strong>
      <div className="operator-modes" aria-label="Layout">
        <button type="button" aria-pressed={layout.mode === 'tile'} onClick={() => layout.setLayout('tile')}><FiGrid/> TILE</button>
        <button type="button" aria-pressed={layout.mode === 'float'} onClick={() => layout.setLayout('float')}><FiCopy/> FLOAT</button>
        <button type="button" disabled={!active} aria-pressed={!!focus} onClick={() => layout.toggleFocus()}><FiMaximize/> FOCUS</button>
      </div>
      <details className="operator-windows" ref={menu}>
        <summary>Janelas</summary>
        <div>{flowTools.filter(t => t.id !== 'manual').map(tool =>
          <button type="button" key={tool.id} onClick={() => {
            layout.open(tool.id)
            if (menu.current) menu.current.open = false
          }}><tool.Icon/> {tool.name}</button>)}
          <button type="button" onClick={() => { layout.reset(); if (menu.current) menu.current.open = false }}>Restaurar layout</button>
        </div>
      </details>
      <span className="operator-account" title={account}>{account}</span>
    </nav>
    <main className="operator-workspace" aria-label="3:flow">
      <FlowWindows layout={layout} manualDestination="" onLauncher={() => {
        if (menu.current) { menu.current.open = true; menu.current.querySelector('button')?.focus() }
      }}>
        {id => {
          switch (id) {
            case 'positions':
              return <Positions execution={execution} projection={positions.projection} nodeSource={nodes} active={active === id}/>
            case 'wallet':
              return <WalletPane key={positions.projection.scope} observation={positions} account={execution.account}
                nodeSource={nodes} active={!focus || focus === id} paperTelemetry={telemetry}/>
            case 'signals':
              return <SignalTape key={JSON.stringify([scope, walletId, campaignId])} visible={!focus || focus === id} destination={{
                venue: session.view.venue, id: isPaper ? walletId || portfolio?.walletId || null : session.view.accountId, label: account,
              }}/>
            case 'executions':
              return <FlowPanel tab={layout.state.executionTab} onTabChange={layout.setExecutionTab} execution={execution} paper={paper}/>
          }
        }}
      </FlowWindows>
    </main>
  </CampaignRequestContext.Provider>
}
