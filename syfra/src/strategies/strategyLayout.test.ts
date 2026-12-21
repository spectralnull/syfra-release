import { describe, expect, it } from 'vitest'
import { restoreStrategyLayout } from './strategyLayout'

describe('research window persistence', () => {
  it('migrates the two-window layout with its order, geometry and focus intact', () => {
    const rect = { x: 0.1, y: 0.15, width: 0.7, height: 0.72 }
    const panels = {
      factory: { open: false, floating: true, rect },
      monitor: { open: true, floating: true, rect },
    }
    const legacy = {
      version: 1,
      first: 'monitor',
      active: 'monitor',
      focus: 'monitor',
      split: 0.42,
      panels,
    }
    const migrated = restoreStrategyLayout(JSON.stringify(legacy))
    expect(migrated).toMatchObject({
      version: 4,
      order: ['monitor', 'factory', 'actions', 'setup'],
      active: 'monitor',
      focus: 'monitor',
      split: 0.42,
      panels: { ...panels, actions: { open: true, floating: true } },
    })
    expect(restoreStrategyLayout(JSON.stringify(migrated))).toEqual(migrated)
  })

  it('migrates the Monitor layout to include Setup and preserves previous closed windows', () => {
    const { panels } = restoreStrategyLayout(null)
    const prior = {
      version: 2,
      active: 'factory',
      focus: null,
      order: ['factory', 'monitor', 'actions'],
      split: 0.54,
      panels: {
        factory: panels.factory,
        monitor: { ...panels.monitor, open: false },
        actions: panels.actions,
      },
    }
    const next = restoreStrategyLayout(JSON.stringify(prior))
    expect(next.panels.setup.open).toBe(false)
    expect(next.panels).not.toHaveProperty('portfolio')
    prior.panels.monitor.open = true
    expect(restoreStrategyLayout(JSON.stringify(prior)).panels.setup.open).toBe(true)
  })

  it('releases focus on the former portfolio and keeps the research layout intact', () => {
    const model = restoreStrategyLayout(null)
    model.panels.setup.floating = true
    const old = {
      ...model,
      version: 3,
      active: 'portfolio',
      focus: 'portfolio',
      order: ['monitor', 'portfolio', 'factory', 'actions', 'setup'],
      panels: { ...model.panels, portfolio: { ...model.panels.setup } },
    }
    const migrated = restoreStrategyLayout(JSON.stringify(old))
    expect(migrated).toEqual({
      ...model,
      active: 'monitor',
      order: ['monitor', 'factory', 'actions', 'setup'],
    })
    expect(restoreStrategyLayout(JSON.stringify(migrated))).toEqual(migrated)
  })

  it('remembers closed actions and restores a usable dock when panel ordering is corrupt', () => {
    const defaults = restoreStrategyLayout(null)
    const layout = restoreStrategyLayout(null)
    layout.panels.actions.open = false
    expect(restoreStrategyLayout(JSON.stringify(layout))).toEqual(layout)
    layout.order = ['actions', 'monitor', 'actions']
    expect(restoreStrategyLayout(JSON.stringify(layout))).toEqual(defaults)
  })
})
