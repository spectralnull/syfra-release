import { useEffect, useReducer, useRef, useState } from 'react'
import type { Rectangle } from './geometry'

export interface WindowPlacement {
  open: boolean
  floating: boolean
  rect: Rectangle
}

export interface WindowLayoutState<Id extends string> {
  active: Id | null
  focus: Id | null
  order: Id[]
  zOrder: Id[]
  splitX: number
  splitY: number
  windows: Record<Id, WindowPlacement>
}

export function useWindowLayout<Id extends string, State extends WindowLayoutState<Id>>(
  key: string,
  load: () => State,
  defaults: () => State,
) {
  const [state, setState] = useState(load)
  const [focusRequest, requestFocus] = useReducer((sequence: number) => sequence + 1, 0)
  const lastFocusRequest = useRef(0)
  function save() {
    try {
      localStorage.setItem(key, JSON.stringify(state))
      return true
    } catch {
      return false
    }
  }
  useEffect(() => {
    save()
  }, [key, state])

  function updateWindow(current: State, id: Id, patch: Partial<WindowPlacement>): State {
    return {
      ...current,
      windows: { ...current.windows, [id]: { ...current.windows[id], ...patch } },
    }
  }
  function bringToFront(current: State, id: Id): State {
    if (current.active === id && current.zOrder.at(-1) === id) return current
    return {
      ...current,
      active: id,
      focus: current.focus ? id : null,
      zOrder: [...current.zOrder.filter((other) => other !== id), id],
    }
  }
  function open(id: Id) {
    setState((current) =>
      bringToFront(
        current.windows[id].open ? current : updateWindow(current, id, { open: true }),
        id,
      ),
    )
    requestFocus()
  }
  function close(id: Id) {
    setState((current) => {
      const next = updateWindow(current, id, { open: false })
      const remaining = next.zOrder.filter((other) => next.windows[other].open)
      return {
        ...next,
        focus: current.focus === id ? null : current.focus,
        active: current.active === id ? (remaining.at(-1) ?? null) : current.active,
      }
    })
  }
  function toggleFocus(id?: Id) {
    setState((current) => {
      const target = id ?? current.active
      if (!target || !current.windows[target].open) return current
      return { ...bringToFront(current, target), focus: current.focus === target ? null : target }
    })
    requestFocus()
  }
  function setLayout(mode: 'tile' | 'float') {
    setState((current) => {
      const windows = { ...current.windows }
      for (const id of current.order) windows[id] = { ...windows[id], floating: mode === 'float' }
      return { ...current, focus: null, windows }
    })
  }
  function toggleFloating(id: Id) {
    setState((current) => ({
      ...bringToFront(updateWindow(current, id, { floating: !current.windows[id].floating }), id),
      focus: null,
    }))
  }
  function swap(a: Id, b: Id) {
    setState((current) => ({
      ...current,
      order: current.order.map((id) => (id === a ? b : id === b ? a : id)),
    }))
  }

  const openIds = state.order.filter((id) => state.windows[id].open)
  const floats = openIds.filter((id) => state.windows[id].floating).length
  const mode = state.focus
    ? 'focus'
    : floats === 0
      ? 'tile'
      : floats === openIds.length
        ? 'float'
        : 'hybrid'

  return {
    state,
    setState,
    mode,
    openCount: openIds.length,
    focusRequest,
    lastFocusRequest,
    open,
    close,
    toggleFocus,
    setLayout,
    toggleFloating,
    swap,
    activate: (id: Id) =>
      setState((current) => (current.windows[id].open ? bringToFront(current, id) : current)),
    setRect: (id: Id, rect: Rectangle) =>
      setState((current) => updateWindow(current, id, { rect })),
    setSplit: (axis: 'splitX' | 'splitY', value: number) =>
      setState((current) => ({ ...current, [axis]: Math.max(0.2, Math.min(0.8, value)) })),
    save,
    reset: () => setState(defaults()),
  }
}

export type WindowLayout<Id extends string> = Omit<
  ReturnType<typeof useWindowLayout<Id, WindowLayoutState<Id>>>,
  'setState'
>
