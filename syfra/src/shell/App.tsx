import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { FiBell, FiCopy, FiFileText, FiGrid, FiLayers, FiMaximize, FiSettings } from 'react-icons/fi'
import { desktopIds, desktopTitles, useDesktopNavigation } from '../workspace/desktops'
import { useSystemLayout, isSystem } from '../system/layout'
import { FlowWindows, useFlowLayout } from '../flow/FlowWindows'
import { isFlowPanel } from '../flow/tools'
import { SignalTape } from '../flow/signals/SignalTape'
import { FlowPanel } from '../execution/FlowPanel'
import { ManualTrading } from '../execution/ManualTrading'
import { Positions, type PositionSelection } from '../flow/positions/Positions'
import type { PositionNodeSource } from '../flow/positions/visual/fieldRenderer'
import { NetClose } from '../flow/netClose'
import { WalletPane } from '../flow/wallet/WalletPane'
import { usePositionMonitor } from '../flow/positions/usePositionMonitor'
import { FlowNotification } from '../flow/positions/FlowNotification'
import { manualDestination, venueName } from '../execution/presentation'
import StrategyDesk, { useStrategyLayout } from '../strategies/StrategyDesk'
import { useStrategyFeed } from '../strategies/data'
import { CommandBar } from './CommandBar'
import { Launcher } from './Launcher'
import { AccountSettings } from './AccountSettings'
import { Notifications } from './Notifications'
import { PowerControls } from './PowerControls'
import { LogWindow } from '../diagnostics/LogWindow'
import { PortfolioSummary } from './PortfolioSummary'
import type { ResearchTarget } from '../research/contract'
import { useResearch } from '../research/useResearch'
import { selectedStockCampaign } from '../research/stockUniverse'
import { requestTarget, selectedResearchTarget } from '../research/target'
import { CampaignScopeContext, campaignScope } from '../research/campaignScope'
import { useWorkerControl } from '../strategies/control/useWorkerControl'
import { useExecution, type ExecutionFeed } from '../execution/useExecution'
import { usePaperPortfolio } from '../strategies/data/usePaperPortfolio'
import type { ShellActions } from './commands'
import type { OpenTarget } from './catalog'
import './desktop.css'
import './accounts.css'

const SystemWindows = lazy(() => import('../system/SystemWindows').then(({ SystemWindows }) => ({
  default: SystemWindows,
})))

type Utility = 'notifications' | 'settings' | 'research-settings' | 'logs' | null

export default function App() {
  const execution = useExecution()
  const scope = campaignScope(selectedResearchTarget(execution))
  const [utility, setUtility] = useState<Utility>(null)
  const transfer = useRef<{ scope: string; text: string } | null>(null)
  const transferredDraft = transfer.current?.scope === scope ? transfer.current?.text : undefined
  useEffect(() => {
    if (transfer.current?.scope === scope) transfer.current = null
  }, [scope])
  function switchResearchAccount(target: ResearchTarget, text: string) {
    const destination = campaignScope(target)
    if (!destination) return
    transfer.current = { scope: destination, text }
    execution.select(target.venue, target.accountId ?? '')
  }
  return <CampaignScopeContext.Provider value={scope}>
    <AccountWorkspace key={scope ?? execution.view.venue + '/unselected'} execution={execution}
      utility={utility} setUtility={setUtility} transferredDraft={transferredDraft} switchResearchAccount={switchResearchAccount} />
  </CampaignScopeContext.Provider>
}

// Switching accounts discards pending renders, retries and selections from the previous
// workspace. Execution itself is shared and continues polling all accounts.
function AccountWorkspace({ execution, utility, setUtility, transferredDraft, switchResearchAccount }: {
  execution: ExecutionFeed
  utility: Utility
  transferredDraft?: string
  switchResearchAccount: (target: ResearchTarget, text: string) => void
  setUtility: (view: Utility) => void
}) {
  const { desktop, navigate, openResearchActions, setOpenResearchActions } = useDesktopNavigation()
  const flow = useFlowLayout()
  const system = useSystemLayout()
  const [healthTarget, setHealthTarget] = useState<{wallet?: string | null; id: string}>()
  const inSystem = desktop === 'system'
  const research = desktop === 'research'
  const inFlow = desktop === 'flow'
  const strategyLayout = useStrategyLayout()
  const layout = research ? strategyLayout : inFlow ? flow : inSystem ? system : null
  const feed = useStrategyFeed(research)
  useEffect(() => {
    if (!openResearchActions) return
    strategyLayout.open('actions')
    if (feed.mode !== 'local') feed.watchLocal()
    setOpenResearchActions(false)
  }, [openResearchActions, strategyLayout, feed, setOpenResearchActions])
  const workers = useWorkerControl(research && feed.mode === 'local')
  const request = useResearch(workers, feed.mode, execution, switchResearchAccount, transferredDraft)
  const { ticket } = request
  const paperReceiptVisible =
    research && strategyLayout.visible.actions &&
    (!strategyLayout.focus || strategyLayout.focus === 'actions') &&
    requestTarget(ticket?.record, ticket?.submission.target)?.venue === 'paper'
  const includePaperWallets = execution.view.venue === 'paper' || paperReceiptVisible
  useEffect(() => execution.poll(includePaperWallets), [execution.poll, includePaperWallets])
  const paperFeed = usePaperPortfolio()
  const activeWallet = execution.status?.paper?.activeWalletId
  const paper =
    execution.view.venue === 'paper' && activeWallet && activeWallet !== (paperFeed.portfolio?.walletId ?? 'default')
      ? {
          portfolio: null,
          loading: false,
          error: 'Awaiting the paper worker snapshot for ' + activeWallet + '.',
        }
      : paperFeed
  const openSettings = () => setUtility('settings')
  const settingsOpen = utility === 'settings' || utility === 'research-settings'
  const [gravity] = useState(() => new NetClose())
  const positions = usePositionMonitor(execution, paper, gravity)
  const [positionNode] = useState<PositionNodeSource>(() => ({ current: null, gravity }))
  const [positionSelection, setPositionSelection] = useState<PositionSelection | null>(null)
  const notice = positions.notices[0]
  const [launcher, setLauncher] = useState(false)
  const closeLauncher = useCallback(() => setLauncher(false), [])
  const openLauncher = useCallback(() => setLauncher(true), [])
  useLayoutEffect(() => {
    gravity.bind(positions.projection, execution, paperFeed.refresh,
      inFlow && !flow.state.focus && !utility && !launcher)
  })
  useEffect(() => {
    const escape = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || !gravity.flight || !['drag', 'armed', 'review'].includes(gravity.flight.phase)) return
      e.preventDefault()
      e.stopPropagation()
      gravity.cancel()
    }
    const hidden = () => { if (document.hidden) gravity.cancel() }
    window.addEventListener('keydown', escape, true)
    document.addEventListener('visibilitychange', hidden)
    return () => {
      window.removeEventListener('keydown', escape, true)
      document.removeEventListener('visibilitychange', hidden)
      gravity.destroy()
    }
  }, [gravity])
  const commandInput = useRef<HTMLInputElement>(null)
  useEffect(() => {
    document.title = 'syfra — ' + desktopTitles[desktop]
  }, [desktop])
  const paperWallet = execution.status?.paper ? activeWallet : paper.portfolio?.walletId
  const flowContext =
    execution.view.venue === 'paper'
      ? ['Paper', paperWallet].filter(Boolean).join(' · ')
      : [
          'Live',
          venueName(execution.view.venue),
          execution.account?.alias,
          execution.account?.environment,
        ]
          .filter(Boolean)
          .join(' · ')
  const context = research
    ? feed.mode === 'local'
      ? 'ALGOMAKERS'
      : 'ALGOMAKERS / REPLAY'
    : inFlow || inSystem
      ? flowContext
      : desktopTitles[desktop]

  function openTool(target: OpenTarget) {
    const id = target === 'orders' ? 'executions' : target
    if (isSystem(id)) {
      navigate('system')
      system.open(id)
    } else if (isFlowPanel(id)) {
      navigate('flow')
      if (target === 'orders') flow.setExecutionTab('Orders')
      flow.open(id)
    } else {
      navigate('research')
      strategyLayout.open(id)
    }
  }
  function openResearchDesk() {
    navigate('research')
    if (!request.editor) strategyLayout.open('actions')
  }
  const actions: ShellActions = { open: openTool, navigate, layout }

  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.isComposing ||
        event.repeat ||
        launcher ||
        document.querySelector('[aria-modal="true"]')
      )
        return
      const target = event.target
      const editing =
        target instanceof HTMLElement &&
        (target.isContentEditable || target.closest('input,textarea,select,[role="textbox"]'))
      if (editing && target !== commandInput.current) return
      if (event.altKey) {
        if (
          event.ctrlKey ||
          event.metaKey ||
          event.shiftKey ||
          event.getModifierState('AltGraph')
        )
          return
        const workspace = desktopIds.find((_, index) => event.key === String(index + 1))
        if (workspace) {
          event.preventDefault()
          navigate(workspace)
        }
        return
      }
      if (
        ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') ||
        event.key === 'F2'
      ) {
        event.preventDefault()
        openLauncher()
      } else if (!editing && event.key === 'Escape' && layout?.state.focus) {
        event.preventDefault()
        layout.toggleFocus()
      }
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [launcher, openLauncher, navigate, layout])

  return (
    <div className="app-shell desktop-shell">
      <header className="topbar">
        <div className="brand">
          <img src="/Silver serpent emblem on transparent background.png" alt="syfra" draggable={false} />
        </div>
        <nav className="desktop-tabs" aria-label="Workspaces">
          {desktopIds.map((id, i) => (
            <a
              key={id}
              href={'#' + id}
              aria-current={desktop === id ? 'page' : undefined}
              aria-keyshortcuts={'Alt+' + (i + 1)}
              title={id + ' workspace (Alt+' + (i + 1) + ')'}
              onClick={(e) => {
                if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
                e.preventDefault()
                navigate(id)
              }}
            >
              {i + 1}:{id}
            </a>
          ))}
        </nav>
        {layout && (
          <>
            <div className="top-layout">
              <select
                className="compact-layout"
                aria-label="Workspace layout"
                value={layout.mode}
                onChange={(event) => {
                  const mode = event.target.value
                  if (mode === 'tile' || mode === 'float') layout.setLayout(mode)
                  else if (mode === 'focus' || mode === 'restore') layout.toggleFocus()
                }}
              >
                <option value="tile">TILE</option>
                <option value="float">FLOAT</option>
                <option value="focus" disabled={!layout.openCount}>
                  FOCUS
                </option>
                {layout.mode === 'focus' && <option value="restore">RESTORE</option>}
                {layout.mode === 'hybrid' && <option value="hybrid">HYBRID</option>}
              </select>
              <div className="layout-controls" role="group" aria-label="Workspace layout">
                <button
                  aria-pressed={layout.mode === 'tile'}
                  onClick={() => layout.setLayout('tile')}
                  title="Tile windows"
                >
                  <FiGrid />
                  Tile
                </button>
                <button
                  aria-pressed={layout.mode === 'float'}
                  onClick={() => layout.setLayout('float')}
                  title="Float windows"
                >
                  <FiCopy />
                  Float
                </button>
                <button
                  aria-pressed={layout.mode === 'focus'}
                  disabled={!layout.openCount}
                  onClick={() => layout.toggleFocus()}
                  title="Toggle focus mode"
                >
                  <FiMaximize />
                  Focus
                </button>
              </div>
            </div>
            <span className="venue desk-venue">
              <FiLayers size={13} />
              {research ? 'ALGOMAKERS' : inFlow ? 'EXECUTION' : flowContext}
            </span>
          </>
        )}
        <PortfolioSummary
          paper={paper}
          execution={execution}
          onOpen={() => openTool('positions')}
        />
        <div className="top-actions" role="group" aria-label="Terminal utilities">
          <button type="button" className="utility-trigger notifications-trigger"
            aria-label="Notificações" title="Notificações" aria-haspopup="dialog"
            aria-expanded={utility === 'notifications'} onClick={() => setUtility('notifications')}>
            <FiBell size={18} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="utility-trigger settings-trigger"
            aria-label="Settings"
            title="Settings"
            aria-haspopup="dialog"
            aria-expanded={settingsOpen}
            onClick={openSettings}
          >
            <FiSettings size={18} aria-hidden="true" />
            {execution.activeAccounts.length > 0 && (
              <span className="execution-count" title="Accounts with live entry or exit management">
                LIVE ×{execution.activeAccounts.length}
              </span>
            )}
          </button>
          <PowerControls liveAccounts={execution.activeAccounts.length} />
          <button
            type="button"
            className="utility-trigger"
            aria-label="Logs"
            title="Logs · errors and warnings"
            aria-haspopup="dialog"
            aria-expanded={utility === 'logs'}
            onClick={() => setUtility('logs')}
          >
            <FiFileText size={17} aria-hidden="true" />
          </button>
        </div>
      </header>
      {research ? (
        <main className="desk research-main" aria-label="Research workspace">
          <StrategyDesk
            execution={execution}
            research={request}
            workers={workers}
            onOpenPositions={() => openTool('positions')}
            onOpenHealth={(id) => { setHealthTarget({wallet: activeWallet, id}); openTool('strategy') }}
            layout={strategyLayout}
            feed={feed}
            paper={paper}
          />
        </main>
      ) : inFlow ? (
        <main className="desk" aria-label={desktopTitles.flow}>
          <FlowWindows layout={flow} onLauncher={openLauncher}
            manualDestination={manualDestination(execution.view.venue, execution.account)}>
            {(id) =>
              id === 'positions' ? (
                <Positions
                  nodeSource={positionNode}
                  projection={positions.projection}
                  execution={execution}
                  active={flow.state.active === 'positions' && !utility && !launcher}
                  requestedSelection={positionSelection}
                  onSettings={openSettings}
                  refreshPaper={paperFeed.refresh}
                />
              ) : id === 'wallet' ? (
                <WalletPane key={positions.projection.scope} observation={positions}
                  active={(!flow.state.focus || flow.state.focus === 'wallet') && !utility && !launcher}
                  nodeSource={positionNode} />
              ) : id === 'manual' ? (
                <ManualTrading execution={execution} onOrders={() => openTool('orders')} />
              ) : id === 'signals' ? (
                <SignalTape
                  visible={!flow.state.focus || flow.state.focus === 'signals'}
                  stockCampaign={selectedStockCampaign(paper.portfolio, execution)}
                  destination={{
                    venue: execution.view.venue,
                    id: (execution.view.venue === 'paper' ? paperWallet : execution.account?.id) ?? null,
                    label: flowContext,
                  }}
                />
              ) : (
                <FlowPanel
                  tab={flow.state.executionTab}
                  onTabChange={flow.setExecutionTab}
                  execution={execution}
                  paper={paper}
                  onSettings={openSettings}
                />
              )
            }
          </FlowWindows>
        </main>
      ) : inSystem ? (
        <main className="desk system-desk" aria-label={desktopTitles.system}>
          <Suspense fallback={<span>Loading System…</span>}>
            <SystemWindows healthTarget={healthTarget?.wallet === activeWallet ? healthTarget?.id : undefined} layout={system} execution={execution} paper={paper}
              projection={positions.projection} onLauncher={openLauncher} />
          </Suspense>
        </main>
      ) : (
        <main className="desk blank-workspace" aria-label={desktopTitles[desktop]}>
          <h1>Workspace</h1>
        </main>
      )}
      <CommandBar
        notification={
          notice && (
            <FlowNotification
              notice={notice}
              count={positions.notices.length}
              onDismiss={() => positions.dismiss(notice.event.id)}
              onInspect={() => {
                setPositionSelection((previous) => ({
                  id: notice.event.positionId,
                  scope: positions.projection.scope,
                  request: (previous?.request ?? 0) + 1,
                }))
                openTool('positions')
                positions.dismiss(notice.event.id)
              }}
            />
          )
        }
        research={request}
        onSettings={section => setUtility(section === 'research' ? 'research-settings' : 'settings')}
        onResearch={openResearchDesk}
        onLocal={feed.mode !== 'local' ? feed.watchLocal : undefined}
        actions={actions}
        desktop={desktop}
        inputRef={commandInput}
        onOpen={openLauncher}
      />
      {utility === 'notifications' && (
        <Notifications initialVenue={execution.view.venue} onClose={() => setUtility(null)} />
      )}
      {settingsOpen && (
        <AccountSettings
          execution={execution}
          openResearchSettings={utility === 'research-settings'}
          onClose={() => {
            setUtility(null)
            if (utility === 'research-settings' && request.editor && !request.visible) request.open()
          }}
          onResearch={() => {
            setUtility(null)
            openResearchDesk()
            request.open()
          }}
        />
      )}
      {utility === 'logs' && <LogWindow onClose={() => setUtility(null)} />}
      {launcher && <Launcher onOpen={openTool} context={context} onClose={closeLauncher} />}
    </div>
  )
}
