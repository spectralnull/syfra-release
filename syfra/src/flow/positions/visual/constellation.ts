import type { FieldPosition } from '../types'

export interface ConstellationPosition {
  id: string
  symbol: string
  side: string
  origin?: FieldPosition['origin']
  originLabel?: string
  notional: number | null
  unrealizedPnl: number | null
  /** Percentage points. 50 means a 50% ROI. */
  roi: number | null
}
export type RoiState = 'unknown' | 'neutral' | 'gain' | 'loss' | 'surge' | 'severe'
const SURGE_ROI = 50
const SEVERE_ROI = -30

/** The two-point release band prevents flicker around the fixed visual thresholds. */
export function classifyRoi(roi: number | null, previous: RoiState): RoiState {
  if (roi === null || !Number.isFinite(roi)) return 'unknown'
  if (roi > SURGE_ROI || (previous === 'surge' && roi > SURGE_ROI - 2)) return 'surge'
  if (roi < SEVERE_ROI || (previous === 'severe' && roi < SEVERE_ROI + 2)) return 'severe'
  if (roi >= 1 || (previous === 'gain' && roi > .65)) return 'gain'
  if (roi <= -1 || (previous === 'loss' && roi < -.65)) return 'loss'
  return 'neutral'
}

export interface FieldCell {
  id: string
  x: number
  y: number
  radius: number | null
  labelY: number
  cellWidth: number
  cellHeight: number
  labelLines: number
}

function fitGrid(columns: number, count: number, w: number, h: number) {
  const cellWidth = w / columns
  const cellHeight = h / Math.ceil(count / columns)
  // Reduce label detail gracefully when a dense account is viewed in a small window.
  const labelLines = cellWidth >= 72 && cellHeight >= 65 ? 2 : cellWidth >= 53 && cellHeight >= 40 ? 1 : 0
  const labelHeight = labelLines ? labelLines * 13 + 6 : 0
  const maxRadius = Math.max(0, Math.min(cellWidth - 4, cellHeight - labelHeight - 4)) / 2.64
  // Balance space for legible labels and space for the corona around each contour.
  const score = maxRadius * Math.min(1, cellWidth / 116) + labelLines * 2
  return { columns, cellWidth, cellHeight, labelHeight, labelLines, maxRadius, score }
}

export function layoutConstellation(positions: readonly ConstellationPosition[], width: number, height: number): FieldCell[] {
  if (!positions.length || width <= 0 || height <= 0) return []
  const pad = Math.min(8, width * .03, height * .03)
  const w = width - pad * 2, h = height - pad * 2
  let grid = fitGrid(1, positions.length, w, h)
  for (let cols = 2; cols <= positions.length; cols++) {
    const candidate = fitGrid(cols, positions.length, w, h)
    if (candidate.score > grid.score) grid = candidate
  }
  const { columns, cellWidth, cellHeight, labelHeight, labelLines } = grid
  // A solitary position deserves more of the viewport; keep portfolio
  // scaling proportional when multiple positions are visible.
  const maxRadius = Math.min(grid.maxRadius, positions.length === 1 ? 132 : 116)
  let maximum = 0
  for (const { notional } of positions) {
    if (notional !== null && Number.isFinite(notional)) maximum = Math.max(maximum, Math.abs(notional))
  }
  return positions.map((p, i) => {
    const row = Math.floor(i / columns), column = i % columns
    const rowLength = Math.min(columns, positions.length - row * columns)
    const y = pad + row * cellHeight + (cellHeight - labelHeight) / 2
    const radius = p.notional !== null && Number.isFinite(p.notional)
      ? maximum > 0 ? maxRadius * Math.sqrt(Math.abs(p.notional) / maximum) : 0
      : null
    return { id: p.id, x: width / 2 + (column - (rowLength - 1) / 2) * cellWidth,
      y, radius, labelY: y + Math.min(maxRadius * 1.26 + 9, (cellHeight - labelHeight) / 2 + 6),
      cellWidth, cellHeight, labelLines }
  })
}

export function positionAt(cells: readonly FieldCell[], x: number, y: number): string | null {
  let nearest: string | null = null, best = Infinity
  for (const cell of cells) {
    const distance = Math.hypot(x - cell.x, y - cell.y)
    const target = Math.min(Math.max(11, (cell.radius ?? 0) * 1.28), cell.cellWidth / 2, cell.cellHeight / 2)
    const onLabel = cell.labelLines > 0 && Math.abs(cell.x - x) <= Math.min(68, cell.cellWidth * .45) &&
      y >= cell.labelY - 6 && y < cell.labelY + cell.labelLines * 13 - 6
    if ((distance <= target || onLabel) && distance < best) { best = distance; nearest = cell.id }
  }
  return nearest
}

export function pixelRatio(width: number, height: number, eco = false) {
  return Math.min(
    eco ? 1 : 1.5,
    window.devicePixelRatio || 1,
    Math.sqrt((eco ? 890_000 : 1_650_000) / Math.max(1, width * height)),
  )
}
