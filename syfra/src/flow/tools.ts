import { FiActivity, FiBriefcase, FiCheckSquare, FiCreditCard, FiEdit3 } from 'react-icons/fi'

export const flowTools = [
  {
    id: 'positions',
    name: 'Positions',
    Icon: FiBriefcase,
    description: 'Position constellation and registry for the selected portfolio',
  },
  {
    id: 'wallet',
    name: 'Wallet',
    Icon: FiCreditCard,
    description: 'Selected portfolio equity, margin and realized PnL',
  },
  {
    id: 'signals',
    name: 'Signals',
    Icon: FiActivity,
    description: 'Strategy events from the campaign signal feed',
  },
  {
    id: 'executions',
    name: 'Executions',
    Icon: FiCheckSquare,
    description: 'Orders, fills and execution history for the selected account',
  },
  {
    id: 'manual', name: 'Manual trading', Icon: FiEdit3,
    description: 'Enviar ordens manuais na conta selecionada',
  },
] as const

export type FlowPanel = (typeof flowTools)[number]['id']

export function isFlowPanel(id: string): id is FlowPanel {
  return flowTools.some((tool) => tool.id === id)
}
