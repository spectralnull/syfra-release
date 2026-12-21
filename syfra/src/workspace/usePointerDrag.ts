import { useEffect, useRef } from 'react'
import type { PointerEvent as ReactPointerEvent } from 'react'

export function usePointerDrag() {
  const active = useRef<AbortController | null>(null)
  useEffect(
    () => () => {
      active.current?.abort()
    },
    [],
  )

  return (
    event: ReactPointerEvent<HTMLElement>,
    move: (event: PointerEvent) => void,
    finish: (event: PointerEvent, cancelled: boolean) => void,
  ) => {
    if (event.button !== 0 || active.current) return
    const id = event.pointerId
    const element: HTMLElement = event.currentTarget
    element.setPointerCapture(id)
    event.preventDefault()
    const controller = new AbortController()
    active.current = controller
    const options = { signal: controller.signal }
    function end(e: PointerEvent) {
      if (e.pointerId !== id) return
      controller.abort()
      active.current = null
      if (element.hasPointerCapture(id)) element.releasePointerCapture(id)
      finish(e, e.type !== 'pointerup')
    }
    element.addEventListener(
      'pointermove',
      (e) => {
        if (e.pointerId === id) move(e)
      },
      options,
    )
    element.addEventListener('pointerup', end, options)
    element.addEventListener('pointercancel', end, options)
    element.addEventListener('lostpointercapture', end, options)
  }
}
