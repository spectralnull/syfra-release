import type { WindowLayoutState } from './useWindowLayout'

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}
function between(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max
}

export function validWindowLayout<Id extends string>(
  value: unknown,
  ids: readonly Id[],
): value is WindowLayoutState<Id> {
  const validOrder = (order: unknown) =>
    Array.isArray(order) && order.length === ids.length && ids.every((id) => order.includes(id))
  if (
    !record(value) ||
    !validOrder(value.order) ||
    !validOrder(value.zOrder) ||
    !between(value.splitX, 0.2, 0.8) ||
    !between(value.splitY, 0.2, 0.8) ||
    !record(value.windows) ||
    Object.keys(value.windows).length !== ids.length
  )
    return false

  const open: Id[] = []
  for (const id of ids) {
    const panel = value.windows[id]
    if (!record(panel) || typeof panel.floating !== 'boolean' || typeof panel.open !== 'boolean')
      return false
    const rect = panel.rect
    if (
      !record(rect) ||
      !between(rect.x, 0, 1) ||
      !between(rect.y, 0, 1) ||
      !between(rect.width, 0.01, 1) ||
      !between(rect.height, 0.01, 1) ||
      rect.x + rect.width > 1.000001 ||
      rect.y + rect.height > 1.000001
    )
      return false
    if (panel.open) open.push(id)
  }
  if (!open.length) return value.active === null && value.focus === null
  return (
    open.some((id) => id === value.active) && (value.focus === null || value.focus === value.active)
  )
}
