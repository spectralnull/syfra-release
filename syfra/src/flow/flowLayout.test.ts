import { describe, expect, it } from 'vitest'
import { flowIds, restoreFlowLayout } from './flowLayout'
import { tileGeometry, gap } from '../workspace/geometry'

const savedTabs = [['Orders', 'Orders'], ['Signals', 'Activity'], ['Trades', 'Activity']] as const

describe('Flow layout', () => {
  it('seeds compact tiles without shrinking an existing v5 workspace', () => {
    const defaults = restoreFlowLayout(null)
    const tiled = flowIds.filter(id => defaults.windows[id].open)
    const { tiles } = tileGeometry(tiled, 1424, 622, defaults.splitX, defaults.splitY)
    expect(tiles.wallet).toMatchObject({ width: 540, height: 278 })
    const custom = { ...defaults, splitX: .56, splitY: .58 }
    custom.windows.wallet.rect.height = .68
    expect(restoreFlowLayout(JSON.stringify(custom))).toEqual(custom)
  })

  it('opens the Wallet next to Positions with Signals and Manual trading below', () => {
    const old = JSON.stringify({ version: 1, active: 'cvd', order: ['oi', 'cvd', 'funding'] })
    for (const raw of [null, old, '{']) {
      const saved = restoreFlowLayout(raw)
      expect(saved.order).toEqual(flowIds)
      expect(saved.active).toBe('positions')
      expect(flowIds.filter((id) => saved.windows[id].open)).toEqual(['positions', 'wallet', 'signals', 'manual'])
      expect(saved.windows.positions.floating).toBe(false)
    }
  })

  it('migrates v1 Orders placement, focus and tab while adding Signals', () => {
    const defaults = restoreFlowLayout(null)
    const { positions, executions } = defaults.windows
    const windows = {
      positions: { ...positions, open: false },
      orders: { open: true, floating: true, rect: { x: 0.1, y: 0.2, width: 0.4, height: 0.6 } },
      executions,
    }
    const legacy = {
      version: 1,
      windows,
      active: 'orders',
      focus: 'orders',
      order: ['orders', 'positions', 'executions'],
      zOrder: ['executions', 'positions', 'orders'],
      splitX: 0.61,
      splitY: 0.42,
    }
    const upgraded = restoreFlowLayout(JSON.stringify(legacy))
    expect(upgraded).toEqual({
      ...legacy,
      version: 5,
      executionTab: 'Orders',
      active: 'executions',
      focus: 'executions',
      order: ['executions', 'positions', 'wallet', 'signals', 'manual'],
      zOrder: ['wallet', 'manual', 'signals', 'positions', 'executions'],
      windows: {
        positions: windows.positions,
        wallet: { ...defaults.windows.wallet, open: false },
        manual: { ...defaults.windows.manual, open: false },
        executions: windows.orders,
        signals: { ...defaults.windows.signals, open: true, floating: true },
      },
    })
    expect(restoreFlowLayout(JSON.stringify(upgraded))).toEqual(upgraded)

    windows.orders.open = false
    const empty = restoreFlowLayout(JSON.stringify({ ...legacy, active: null, focus: null }))
    expect(flowIds.some((id) => empty.windows[id].open)).toBe(false)
    upgraded.windows.signals.open = false
    expect(restoreFlowLayout(JSON.stringify(upgraded)).windows.signals.open).toBe(false)
  })

  it('retains the open Executions frame when merging two v2 windows', () => {
    const defaults = restoreFlowLayout(null)
    const windows = {
      positions: defaults.windows.positions, signals: defaults.windows.signals,
      orders: { open: true, floating: true, rect: { x: 0, y: 0, width: 0.8, height: 0.7 } },
      executions: { ...defaults.windows.executions, open: true },
    }
    const legacy = {
      version: 2,
      windows,
      active: 'orders',
      focus: 'orders',
      splitX: 0.52,
      splitY: 0.5,
      order: ['positions', 'orders', 'executions', 'signals'],
      zOrder: ['executions', 'positions', 'signals', 'orders'],
    }
    const merged = restoreFlowLayout(JSON.stringify(legacy))
    expect(merged.order).toEqual(['positions', 'wallet', 'executions', 'signals', 'manual'])
    expect(merged.zOrder).toEqual(['wallet', 'manual', 'positions', 'signals', 'executions'])
    expect(merged.windows.executions).toEqual(windows.executions)
    expect(merged).toMatchObject({
      active: 'executions', focus: 'executions', executionTab: 'Orders',
    })
    const inactive = restoreFlowLayout(
      JSON.stringify({ ...legacy, active: 'positions', focus: null }),
    )
    expect(inactive).toMatchObject({ active: 'positions', focus: null, executionTab: 'Fills' })
    expect(inactive.zOrder).toEqual(['wallet', 'manual', 'executions', 'positions', 'signals'])
  })

  it.each(savedTabs)('restores v3 with %s mapped to %s while preserving the layout', (tab, expected) => {
    const { positions, signals, executions } = restoreFlowLayout(null).windows
    const previous = { version: 3, active: 'executions', focus: 'executions', executionTab: tab,
      order: ['signals', 'positions', 'executions'], zOrder: ['positions', 'signals', 'executions'],
      splitX: 0.7, splitY: 0.6, windows: { positions, signals, executions: { ...executions, open: true } } }
    const restored = restoreFlowLayout(JSON.stringify(previous))
    expect(restored).toMatchObject({ ...previous, version: 5, executionTab: expected,
      windows: { ...previous.windows, manual: { open: false }, wallet: { open: true } },
      order: ['signals', 'positions', 'wallet', 'executions', 'manual'], zOrder: ['wallet', 'manual', ...previous.zOrder] })
  })
  it.each(savedTabs)('restores v4 with %s mapped to %s while adding Wallet', (tab, expected) => {
    const { positions, signals, executions, manual } = restoreFlowLayout(null).windows
    const previous = {
      version: 4, active: 'positions', focus: 'positions', executionTab: tab, splitX: 0.65, splitY: 0.46,
      order: ['executions', 'manual', 'positions', 'signals'], zOrder: ['signals', 'manual', 'executions', 'positions'],
      windows: { positions: { ...positions, floating: true, rect: { x: 0.15, y: 0.05, width: 0.65, height: 0.8 } },
        signals: { ...signals, open: false }, executions: { ...executions, open: true }, manual },
    }
    const saved = restoreFlowLayout(JSON.stringify(previous))
    expect(saved).toMatchObject({ ...previous, version: 5, executionTab: expected,
      windows: { ...previous.windows, wallet: { open: true, floating: true } },
      order: ['executions', 'manual', 'positions', 'wallet', 'signals'], zOrder: ['wallet', ...previous.zOrder] })
    saved.windows.wallet.open = false
    expect(restoreFlowLayout(JSON.stringify(saved))).toEqual(saved)
  })

  it('tiles four visible Flow windows at the existing column divider', () => {
    const { tiles, splitWidth, splitHeight } = tileGeometry(flowIds.filter(id => id !== 'wallet'), 1366, 710, 0.55, 0.48)
    expect(tiles.positions).toEqual({ x: 0, y: 0, width: splitWidth, height: splitHeight })
    expect(tiles.signals).toMatchObject({ x: splitWidth + gap, y: 0, height: splitHeight })
    expect(tiles.executions).toEqual({ x: 0, y: splitHeight + gap, width: splitWidth, height: 710 - splitHeight - gap })
    expect(tiles.manual).toEqual({
      x: splitWidth + gap,
      y: splitHeight + gap,
      width: 1366 - splitWidth - gap,
      height: 710 - splitHeight - gap,
    })
  })

  it.each([[1366, 710], [1920, 1020]])('tiles five windows in two complete rows at %i × %i', (w, h) => {
    const { tiles, splitWidth, splitHeight, stacked } = tileGeometry(flowIds, w, h, 0.55, 0.48)
    expect(stacked).toBe(false)
    expect(tiles.positions).toEqual({ x: 0, y: 0, width: splitWidth, height: splitHeight })
    expect(tiles.wallet).toEqual({ x: splitWidth + gap, y: 0, width: w - splitWidth - gap, height: splitHeight })
    let x = 0
    for (const id of ['signals', 'executions', 'manual'] as const) {
      const tile = tiles[id]!
      expect(tile.x).toBeCloseTo(x)
      expect(tile.y).toBe(splitHeight + gap)
      expect(tile.height).toBe(h - tile.y)
      expect(tile.width).toBeGreaterThanOrEqual(310)
      x += tile.width + gap
    }
    expect(x - gap).toBeCloseTo(w)
  })

  it.each([375, 900])('stacks five Flow windows when the ledger row cannot fit at width %i', (w) => {
    const stacked = tileGeometry(flowIds, w, 680, 0.55, 0.48)
    let y = 0
    for (const id of flowIds) {
      expect(stacked.tiles[id]).toMatchObject({ x: 0, y, width: w })
      y += stacked.tiles[id]!.height + gap
    }
    expect(stacked.canvasHeight).toBe(y - gap)
  })

  it('restores floating bounds, tile order, focus and closed windows', () => {
    const saved = restoreFlowLayout(null)
    saved.active = saved.focus = 'executions'
    saved.executionTab = 'Orders'
    saved.windows.executions.open = true
    saved.windows.executions.floating = true
    saved.windows.executions.rect = { x: 0.1, y: 0.2, width: 0.62, height: 0.55 }
    saved.windows.positions.open = false
    saved.order.reverse()
    expect(restoreFlowLayout(JSON.stringify(saved))).toEqual(saved)
    for (const [executionTab, expected] of savedTabs) {
      expect(restoreFlowLayout(JSON.stringify({ ...saved, executionTab }))).toEqual({
        ...saved, executionTab: expected,
      })
    }
    expect(restoreFlowLayout(JSON.stringify({ ...saved, executionTab: 'unknown' }))).toEqual(
      restoreFlowLayout(null),
    )
    saved.windows.executions.open = false
    expect(restoreFlowLayout(JSON.stringify(saved))).toEqual(restoreFlowLayout(null))
  })
})
