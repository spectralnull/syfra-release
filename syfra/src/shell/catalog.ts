import {
  FiActivity,
  FiBarChart2,
  FiPlay,
  FiSliders,
} from 'react-icons/fi'
import { systemTools } from '../system/layout'
import { flowTools } from '../flow/tools'

export const researchTools = [
  {
    id: 'factory',
    name: 'Strategy Factory',
    Icon: FiActivity,
    description: 'Inspect strategies in the testing queue',
  },
  {
    id: 'monitor',
    name: 'Approval Monitor',
    Icon: FiBarChart2,
    description: 'Browse Factory approvals',
  },
  {
    id: 'setup',
    name: 'Setup',
    Icon: FiSliders,
    description: 'Inspect the selected strategy, rules and receipts',
  },
  {
    id: 'actions',
    name: 'Actions',
    Icon: FiPlay,
    description: 'Controlar Factory e Monitor, revisar pesquisas e reproduzir campanhas',
  },
] as const
export const launcherTools = [...researchTools, ...flowTools, ...systemTools] as const
export type OpenTarget = (typeof launcherTools)[number]['id'] | 'orders'
