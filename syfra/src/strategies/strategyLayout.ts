import { useEffect, useRef, useState } from 'react'
import { clamp, type Rectangle } from '../workspace/geometry'

export const panelIds = ['factory', 'monitor', 'actions', 'setup'] as const
export type StrategyPanel = (typeof panelIds)[number]
type PanelState = { open: boolean; floating: boolean; rect: Rectangle }
type LayoutState = {
  version: 4
  active: StrategyPanel
  focus: StrategyPanel | null
  order: StrategyPanel[]
  split: number
  rowSplit: number
  panels: Record<StrategyPanel, PanelState>
}

const storageKey = 'syfra.strategy-layout.v4'
const initial = (): LayoutState => ({
  version: 4,
  active: 'factory',
  order: [...panelIds],
  focus: null,
  split: 0.55,
  rowSplit: 0.54,
  panels: {
    factory: { open: true, floating: false, rect: { x: 0.02, y: 0.02, width: 0.58, height: 0.86 } },
    monitor: { open: true, floating: false, rect: { x: 0.43, y: 0.12, width: 0.55, height: 0.86 } },
    setup: { open: true, floating: false, rect: { x: 0.44, y: 0.44, width: 0.53, height: 0.52 } },
    actions: { open: true, floating: false, rect: { x: 0.04, y: 0.7, width: 0.42, height: 0.24 } },
  },
})

export function restoreStrategyLayout(serialized: string | null): LayoutState {
  try {
    const saved = JSON.parse(serialized ?? 'null')
    if (saved?.version === 1) {
      if (
        !['factory', 'monitor'].includes(saved.first) ||
        !['factory', 'monitor'].includes(saved.active)
      )
        return initial()
      saved.order = [saved.first, saved.first === 'factory' ? 'monitor' : 'factory', 'actions']
      const actions = initial().panels.actions
      actions.floating = saved.panels.factory.floating && saved.panels.monitor.floating
      saved.panels.actions = actions
      saved.version = 2
      delete saved.first
    }
    if (saved?.version === 2) {
      if (
        !Array.isArray(saved.order) ||
        saved.order.length !== 3 ||
        !['factory', 'monitor', 'actions'].every((id) => saved.order.includes(id))
      )
        return initial()
      const additions = initial().panels
      saved.panels.setup = {
        ...additions.setup,
        open: saved.panels.monitor.open,
        floating: saved.panels.monitor.floating,
      }
      saved.order.push('setup')
      saved.rowSplit = 0.54
      saved.version = 4
    }
    if (saved?.version === 3) {
      if (!Array.isArray(saved.order) || saved.order.length !== 5 || !saved.order.includes('portfolio'))
        return initial()
      saved.order = saved.order.filter((id: string) => id !== 'portfolio')
      delete saved.panels.portfolio
      if (saved.active === 'portfolio')
        saved.active = saved.order.find((id: StrategyPanel) => saved.panels[id]?.open) ?? 'factory'
      if (saved.focus === 'portfolio') saved.focus = null
      if (saved.rowSplit === undefined) saved.rowSplit = 0.54
      saved.version = 4
    }
    if (
      saved?.version !== 4 ||
      !panelIds.includes(saved.active) ||
      !Array.isArray(saved.order) ||
      saved.order.length !== panelIds.length ||
      !panelIds.every((id) => saved.order.includes(id)) ||
      !Number.isFinite(saved.split) ||
      saved.split < 0.3 ||
      saved.split > 0.7 ||
      !Number.isFinite(saved.rowSplit) ||
      saved.rowSplit < 0.3 ||
      saved.rowSplit > 0.7
    )
      return initial()
    for (const id of panelIds) {
      const panel = saved.panels[id]
      const rect = panel.rect
      if (
        typeof panel.open !== 'boolean' ||
        typeof panel.floating !== 'boolean' ||
        !['x', 'y', 'width', 'height'].every(
          (key) => typeof rect[key] === 'number' && Number.isFinite(rect[key]),
        ) ||
        rect.x < 0 ||
        rect.y < 0 ||
        rect.width <= 0 ||
        rect.height <= 0 ||
        rect.x + rect.width > 1.000001 ||
        rect.y + rect.height > 1.000001
      )
        return initial()
    }
    if (
      saved.focus !== null &&
      (!panelIds.includes(saved.focus) ||
        !saved.panels[saved.focus].open ||
        saved.focus !== saved.active)
    )
      return initial()
    if (!saved.panels[saved.active].open)
      saved.active = panelIds.find((id) => saved.panels[id].open) ?? saved.active
    return saved
  } catch {
    return initial()
  }
}

function readLayout() {
  try {
    return restoreStrategyLayout(
      localStorage.getItem(storageKey) ??
        localStorage.getItem('syfra.strategy-layout.v3') ??
        localStorage.getItem('syfra.strategy-layout.v2') ??
        localStorage.getItem('syfra.strategy-layout.v1'),
    )
  } catch {
    return initial()
  }
}

function persist(state: LayoutState) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(state))
    return true
  } catch {
    return false
  }
}

export function useStrategyLayout() {
  const [state, set] = useState<LayoutState>(readLayout)
  const [reveal, setReveal] = useState(0)
  const lastReveal = useRef(0)
  useEffect(() => {
    persist(state)
  }, [state])
  const { order, panels } = state
  const visible = {
    factory: panels.factory.open,
    monitor: panels.monitor.open,
    actions: panels.actions.open,
    setup: panels.setup.open,
  }
  const openCount = order.filter((id) => visible[id]).length
  const floatCount = order.filter((id) => visible[id] && panels[id].floating).length
  const mode = state.focus
    ? 'focus'
    : !floatCount
      ? 'tile'
      : floatCount === openCount
        ? 'float'
        : 'hybrid'
  const update = (s: LayoutState, id: StrategyPanel, changes: Partial<PanelState>) => ({
    ...s.panels,
    [id]: { ...s.panels[id], ...changes },
  })
  function open(id: StrategyPanel) {
    set((s) => ({
      ...s,
      active: id,
      focus: s.focus ? id : null,
      panels: update(s, id, { open: true }),
    }))
    setReveal((v) => v + 1)
  }
  return {
    state,
    active: state.active,
    focus: state.focus,
    visible,
    openCount,
    mode,
    order,
    reveal,
    lastReveal,
    open,
    save: () => persist(state),
    close: (id: StrategyPanel) =>
      set((s) => ({
        ...s,
        panels: update(s, id, { open: false }),
        focus: s.focus === id ? null : s.focus,
        active:
          s.active === id
            ? (s.order.find((next) => next !== id && s.panels[next].open) ?? id)
            : s.active,
      })),
    activate: (id: StrategyPanel) =>
      set((s) => (s.active === id ? s : { ...s, active: id, focus: s.focus ? id : null })),
    setLayout: (layout: 'tile' | 'float') =>
      set((s) => ({
        ...s,
        focus: null,
        panels: {
          factory: { ...s.panels.factory, floating: layout === 'float' },
          monitor: { ...s.panels.monitor, floating: layout === 'float' },
          actions: { ...s.panels.actions, floating: layout === 'float' },
          setup: { ...s.panels.setup, floating: layout === 'float' },
        },
      })),
    toggleFloating: (id: StrategyPanel) =>
      set((s) => ({
        ...s,
        active: id,
        focus: null,
        panels: update(s, id, { floating: !s.panels[id].floating }),
      })),
    toggleFocus: (id?: StrategyPanel) => {
      set((s) => {
        const target = id ?? s.active
        return s.panels[target].open
          ? { ...s, active: target, focus: s.focus === target ? null : target }
          : s
      })
      setReveal((v) => v + 1)
    },
    swap: (source: StrategyPanel, target: StrategyPanel) =>
      set((s) => ({
        ...s,
        order: s.order.map((id) => (id === source ? target : id === target ? source : id)),
      })),
    setRect: (id: StrategyPanel, rect: Rectangle) =>
      set((s) => ({ ...s, panels: update(s, id, { rect }) })),
    setRowSplit: (value: number) => set((s) => ({ ...s, rowSplit: clamp(value, 0.3, 0.7) })),
    setSplit: (value: number) => set((s) => ({ ...s, split: clamp(value, 0.3, 0.7) })),
    reset: () => set(initial()),
  }
}
export type StrategyLayout = ReturnType<typeof useStrategyLayout>
