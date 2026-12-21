import { PortfolioPanel } from '../strategies/PaperPortfolio'
import type { PaperFeed } from '../strategies/data/usePaperPortfolio'
import { LivePortfolio } from './LivePortfolio'
import { executionTabs, type ExecutionTab } from './tabs'
import type { ExecutionFeed } from './useExecution'
import { StockReport } from '../research/StockReport'
import { selectedStockCampaign } from '../research/stockUniverse'

export function FlowPanel({
  tab,
  onTabChange,
  execution,
  paper,
  onSettings,
}: {
  tab: ExecutionTab
  onTabChange: (tab: ExecutionTab) => void
  execution: ExecutionFeed
  paper: PaperFeed
  onSettings: () => void
}) {
  const isPaper = execution.view.venue === 'paper'

  const navigation = (
    <>
    <StockReport universe={selectedStockCampaign(paper.portfolio, execution)?.universe} />
    <div className="pp-tabs" role="group" aria-label={(isPaper ? 'Paper' : 'Live') + ' executions views'}>
      {executionTabs.map((name) => (
        <button key={name} type="button" aria-pressed={tab === name} onClick={() => onTabChange(name)}>
          {name}
        </button>
      ))}
    </div>
    </>
  )
  return isPaper ? (
    <PortfolioPanel paper={paper} active={tab}>{navigation}</PortfolioPanel>
  ) : (
    <LivePortfolio execution={execution} active={tab} onSettings={onSettings}>
      {navigation}
    </LivePortfolio>
  )
}
