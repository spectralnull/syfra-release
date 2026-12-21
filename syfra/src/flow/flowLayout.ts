import { isExecutionTab, type ExecutionTab } from '../execution/tabs'
import { validWindowLayout } from '../workspace/layoutState'
import { useWindowLayout, type WindowLayoutState } from '../workspace/useWindowLayout'
import { flowTools, type FlowPanel } from './tools'

export type { FlowPanel } from './tools'
export const flowIds = flowTools.map((tool) => tool.id)
type FlowState = WindowLayoutState<FlowPanel> & { version: 5; executionTab: ExecutionTab }

const storageKey = 'syfra.flow-layout.v5'
const v1Ids = ['positions', 'orders', 'executions'] as const
const v2Ids = [...v1Ids, 'signals'] as const
const v3Ids = ['positions', 'signals', 'executions'] as const
const v4Ids = [...v3Ids, 'manual'] as const
type V4State = WindowLayoutState<(typeof v4Ids)[number]> & { executionTab: ExecutionTab }

function walletWindow(open: boolean, floating = false) {
  return { open, floating, rect: { x: 0.59, y: 0.04, width: 0.39, height: 0.4 } }
}
function manualWindow(open = false) {
  return { open, floating: false, rect: { x: 0.42, y: 0.37, width: 0.55, height: 0.58 } }
}
type PreviousPanel = (typeof v2Ids)[number]

function defaultFlowLayout(): FlowState {
  // Seed only a new split. The window manager owns subsequent resizes and
  // persists both fractions, including custom v5 layouts.
  const width = typeof window === 'undefined' ? 1440 : window.innerWidth
  const height = typeof window === 'undefined' ? 720 : window.innerHeight
  return {
    version: 5,
    executionTab: 'Fills',
    active: 'positions',
    focus: null,
    order: [...flowIds],
    zOrder: ['executions', 'manual', 'signals', 'wallet', 'positions'],
    splitX: Math.max(.56, Math.min(.66, 1 - Math.max(540, width * .34) / Math.max(1, width - 28))),
    splitY: Math.min(.55, Math.max(278, height * .32) / Math.max(1, height - 110)),
    windows: {
      manual: manualWindow(true),
      wallet: walletWindow(true),
      positions: {
        open: true,
        floating: false,
        rect: { x: 0.02, y: 0.03, width: 0.56, height: 0.76 },
      },
      signals: {
        open: true,
        floating: false,
        rect: { x: 0.44, y: 0.12, width: 0.54, height: 0.68 },
      },
      executions: {
        open: false,
        floating: false,
        rect: { x: 0.42, y: 0.46, width: 0.56, height: 0.5 },
      },
    },
  }
}

function addWallet(saved: V4State): FlowState {
  const order: FlowPanel[] = [...saved.order]
  order.splice(order.indexOf('positions') + 1, 0, 'wallet')
  return {
    ...saved,
    version: 5,
    order,
    zOrder: ['wallet', ...saved.zOrder],
    windows: { ...saved.windows, wallet: walletWindow(saved.windows.positions.open, saved.windows.positions.floating) },
  }
}

function mergeOrders(saved: WindowLayoutState<PreviousPanel>): V4State {
  const { orders, executions, positions, signals } = saved.windows
  const useOrdersPlacement = orders.open && !executions.open
  const drop = useOrdersPlacement ? 'executions' : 'orders'
  const rename = (id: PreviousPanel) => (id === 'orders' ? 'executions' : id)
  const mergeOrder = (ids: PreviousPanel[]) => ids.filter((id) => id !== drop).map(rename)
  const zOrder = mergeOrder(saved.zOrder)
  return {
    ...saved,
    executionTab: useOrdersPlacement || saved.active === 'orders' ? 'Orders' : 'Fills',
    active: saved.active && rename(saved.active),
    focus: saved.focus && rename(saved.focus),
    order: [...mergeOrder(saved.order), 'manual'],
    zOrder:
      saved.active === 'orders'
        ? ['manual', ...zOrder.filter((id) => id !== 'executions'), 'executions']
        : ['manual', ...zOrder],
    windows: { positions, signals, executions: useOrdersPlacement ? orders : executions, manual: manualWindow() },
  }
}

export function restoreFlowLayout(serialized: string | null): FlowState {
  try {
    const saved: unknown = JSON.parse(serialized ?? 'null')
    if (saved && typeof saved === 'object' && 'executionTab' in saved &&
        (saved.executionTab === 'Signals' || saved.executionTab === 'Trades')) {
      saved.executionTab = 'Activity'
    }
    if (
      validWindowLayout(saved, flowIds) &&
      'version' in saved && saved.version === 5 &&
      'executionTab' in saved && isExecutionTab(saved.executionTab)
    )
      return { ...saved, version: 5, executionTab: saved.executionTab }
    if (validWindowLayout(saved, v4Ids) && 'version' in saved && saved.version === 4 &&
        'executionTab' in saved && isExecutionTab(saved.executionTab))
      return addWallet({ ...saved, executionTab: saved.executionTab })
    if (validWindowLayout(saved, v3Ids) && 'version' in saved && saved.version === 3 &&
        'executionTab' in saved && isExecutionTab(saved.executionTab))
      return addWallet({ ...saved, executionTab: saved.executionTab, order: [...saved.order, 'manual'],
        zOrder: ['manual', ...saved.zOrder], windows: { ...saved.windows, manual: manualWindow() } })
    if (validWindowLayout(saved, v2Ids) && 'version' in saved && saved.version === 2)
      return addWallet(mergeOrders(saved))
    if (validWindowLayout(saved, v1Ids) && 'version' in saved && saved.version === 1) {
      const visible = saved.order.filter((id) => saved.windows[id].open)
      return addWallet(mergeOrders({
        ...saved,
        order: [...saved.order, 'signals'],
        zOrder: ['signals', ...saved.zOrder],
        windows: {
          ...saved.windows,
          signals: {
            ...defaultFlowLayout().windows.signals,
            open: visible.length > 0,
            floating: visible.length > 0 && visible.every((id) => saved.windows[id].floating),
          },
        },
      }))
    }
  } catch {
    // Recover the execution workspace for unreadable or incompatible storage.
  }
  return defaultFlowLayout()
}

export function useFlowLayout() {
  const { setState, ...layout } = useWindowLayout<FlowPanel, FlowState>(
    storageKey,
    () => {
      try {
        return restoreFlowLayout(
          localStorage.getItem(storageKey) ??
            localStorage.getItem('syfra.flow-layout.v4') ??
            localStorage.getItem('syfra.flow-layout.v3') ??
            localStorage.getItem('syfra.flow-layout.v2') ??
            localStorage.getItem('syfra.flow-layout.v1'),
        )
      } catch {
        return defaultFlowLayout()
      }
    },
    defaultFlowLayout,
  )
  return {
    ...layout,
    setExecutionTab: (executionTab: ExecutionTab) =>
      setState((state) => (state.executionTab === executionTab ? state : { ...state, executionTab })),
  }
}
