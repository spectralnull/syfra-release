import { FiActivity, FiBarChart2, FiDollarSign, FiShield, FiTrendingUp } from 'react-icons/fi'
import { validWindowLayout } from '../workspace/layoutState'
import { useWindowLayout, type WindowLayoutState } from '../workspace/useWindowLayout'

export const systemTools = [
  { id: 'financial', name: 'Financial', description: 'capital intelligence', Icon: FiDollarSign },
  { id: 'risk', name: 'Risk', description: 'exposure intelligence', Icon: FiShield },
  { id: 'strategy', name: 'Strategy', description: 'alpha intelligence', Icon: FiActivity },
  { id: 'regime', name: 'Market', description: 'regime intelligence', Icon: FiBarChart2 },
  { id: 'strategy-chart', name: 'Strategy Chart', description: 'trade history', Icon: FiTrendingUp },
] as const
export type Panel = (typeof systemTools)[number]['id']
const ids = systemTools.map((t) => t.id)
export const isSystem = (id: string): id is Panel => ids.some((value) => value === id)
const key = 'syfra.system-layout.v1'

export function defaultSystem(): WindowLayoutState<Panel> {
  const tile = (x: number, y: number) => ({
    open: true,
    floating: false,
    rect: { x, y, width: 0.48, height: 0.47 },
  })
  return {
    active: 'financial',
    focus: null,
    order: [...ids],
    zOrder: [...ids.slice(1), 'financial'],
    splitX: 0.5,
    splitY: 0.5,
    windows: {
      financial: tile(0.01, 0.02),
      risk: tile(0.51, 0.02),
      strategy: tile(0.01, 0.51),
      regime: tile(0.51, 0.51),
      'strategy-chart': { open: false, floating: true, rect: { x: 0.08, y: 0.05, width: 0.84, height: 0.9 } },
    },
  }
}

export function useSystemLayout() {
  return useWindowLayout<Panel, WindowLayoutState<Panel>>(
    key,
    () => {
      try {
        const saved: unknown = JSON.parse(localStorage.getItem(key) ?? 'null')
        if (validWindowLayout(saved, ids)) return saved
      } catch {
        /* Start tiled if storage is unavailable. */
      }
      return defaultSystem()
    },
    defaultSystem,
  )
}
