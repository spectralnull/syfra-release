import type { CSSProperties } from 'react'
import type { StrategyPanel } from './strategyLayout'

export function tileGrid(tiled: StrategyPanel[], stacked: boolean, split: number): CSSProperties {
  if (tiled.length < 2)
    return { gridTemplateAreas: tiled.length ? '"' + tiled[0] + '"' : undefined }
  if (stacked || (tiled.length === 2 && tiled.includes('actions'))) {
    const height = { factory: 520, monitor: 345, setup: 320, actions: 0 }
    return {
      gridTemplateAreas: tiled.map((id) => '"' + id + '"').join(' '),
      gridTemplateRows: tiled
        .map((id) => (id === 'actions' ? 'auto' : stacked ? height[id] + 'px' : 'minmax(0,1fr)'))
        .join(' '),
      rowGap: 8,
    }
  }

  const columns = [tiled.filter((_, i) => i % 2 === 0), tiled.filter((_, i) => i % 2 === 1)]
  // Keep an actions-only column compact when another data window can share it.
  if (columns[1].length === 1 && columns[1][0] === 'actions') {
    columns[1].unshift(columns[0].pop()!)
  }
  const data = columns.map((col) => col.filter((id) => id !== 'actions'))
  const stops = [
    ...new Set(data.flatMap((col) => col.map((_, i) => i / col.length)).concat(1)),
  ].sort((a, b) => a - b)
  const actionColumn = columns.findIndex((col) => col.includes('actions'))
  const actionStop =
    actionColumn < 0 ? -1 : columns[actionColumn].indexOf('actions') / data[actionColumn].length

  const areas: string[] = []
  const heights: string[] = []
  function row(at: number, isAction: boolean, track: string) {
    const ids = data.map((col, i) => {
      if (isAction && i === actionColumn) return 'actions'
      return col[Math.min(col.length - 1, Math.floor(at * col.length))]
    })
    areas.push('"' + ids[0] + ' divider ' + ids[1] + '"')
    heights.push(track)
  }
  for (const [index, start] of stops.entries()) {
    if (start === actionStop) row(start, true, 'fit-content(45%)')
    const end = stops[index + 1]
    if (end !== undefined) row((start + end) / 2, false, 'minmax(0,' + (end - start) + 'fr)')
  }
  return {
    gridTemplateColumns: 'minmax(0,' + split + 'fr) 12px minmax(0,' + (1 - split) + 'fr)',
    gridTemplateAreas: areas.join(' '),
    gridTemplateRows: heights.join(' '),
    rowGap: 8,
  }
}

// Keep the approval list and its inspector on independent vertical proportions,
// even as Actions gains or loses status lines in the neighbouring column.
export function registryGrid(
  tiled: StrategyPanel[],
  order: StrategyPanel[],
  split: number,
  rowSplit: number,
) {
  const side = order.indexOf('monitor') % 2
  const column = (which: number) => order.filter((id, i) => i % 2 === which && tiled.includes(id))
  const registry = column(side)
  const adjacent = column(1 - side)
  if (
    registry.length !== 2 ||
    !registry.includes('setup') ||
    !registry.includes('monitor') ||
    adjacent.filter((id) => id !== 'actions').length > 1 ||
    (adjacent.length === 1 && adjacent[0] === 'actions')
  )
    return null

  const [top, bottom] = registry
  const neighbor = adjacent.find((id) => id !== 'actions')
  const area = (id: StrategyPanel, other: StrategyPanel | undefined) =>
    '"' + (!other ? id : side === 0 ? id + ' divider ' + other : other + ' divider ' + id) + '"'
  const areas = [area(top, neighbor), area(bottom, neighbor)]
  const heights = ['minmax(0, calc(' + 100 * rowSplit + '% - 4px))', 'minmax(0,1fr)']
  if (adjacent.includes('actions')) {
    const above = adjacent[0] === 'actions'
    // Reserve room for both research windows even on short viewports.
    const compact =
      'fit-content(min(45%, calc(' + 100 * (above ? rowSplit : 1 - rowSplit) + '% - 14px)))'
    if (above) {
      areas.unshift(area(top, 'actions'))
      heights.splice(
        0,
        2,
        compact,
        'minmax(0,1fr)',
        'minmax(0, calc(' + 100 * (1 - rowSplit) + '% - 4px))',
      )
    } else {
      areas.push(area(bottom, 'actions'))
      heights.push(compact)
    }
  }
  return {
    anchor: top,
    twoColumns: !!neighbor,
    style: {
      gridTemplateColumns: neighbor
        ? 'minmax(0,' + split + 'fr) 12px minmax(0,' + (1 - split) + 'fr)'
        : undefined,
      gridTemplateAreas: areas.join(' '),
      gridTemplateRows: heights.join(' '),
      rowGap: 8,
    } satisfies CSSProperties,
  }
}
