import { useEffect, useState } from 'react'

export const desktopIds = ['market', 'research', 'flow', 'macro', 'system'] as const
export type DesktopId = (typeof desktopIds)[number]

export const desktopTitles: Record<DesktopId, string> = {
  market: 'Market workspace',
  research: 'Strategy research',
  flow: 'Flow workspace',
  macro: 'Macro workspace',
  system: 'System workspace',
}

export function parseDesktop(value: string | null): DesktopId | undefined {
  return desktopIds.find(
    (id, index) => value === id || value === String(index + 1) || value === index + 1 + ':' + id,
  )
}

const navigationKey = 'syfra.desktop.v1'
const researchActionsLink = '#research/actions'

function linkedDesktop(hash: string) {
  if (hash === researchActionsLink) return 'research'
  if (hash === '#2:flow') return 'flow'
  if (hash === '#3:research') return 'research'
  return parseDesktop(hash.slice(1))
}

function initialDesktop(): DesktopId {
  const linked = linkedDesktop(window.location.hash)
  if (linked) return linked
  try {
    return parseDesktop(localStorage.getItem(navigationKey)) ?? 'flow'
  } catch {
    return 'flow'
  }
}

export function useDesktopNavigation() {
  const [desktop, setDesktop] = useState<DesktopId>(initialDesktop)
  const [openResearchActions, setOpenResearchActions] = useState(false)
  useEffect(() => {
    const syncHash = () => {
      const hash = window.location.hash
      const selected = linkedDesktop(hash)
      if (selected) {
        setDesktop(selected)
        if (hash === researchActionsLink) setOpenResearchActions(true)
        if (hash !== '#' + selected)
          window.history.replaceState(window.history.state, '', '#' + selected)
      }
    }
    if (linkedDesktop(window.location.hash)) syncHash()
    else {
      window.history.replaceState(window.history.state, '', '#' + initialDesktop())
    }
    window.addEventListener('hashchange', syncHash)
    return () => window.removeEventListener('hashchange', syncHash)
  }, [])
  useEffect(() => {
    try {
      localStorage.setItem(navigationKey, desktop)
    } catch {
      /* Navigation also works in memory. */
    }
  }, [desktop])
  function navigate(id: DesktopId) {
    setDesktop(id)
    if (window.location.hash !== '#' + id) window.location.hash = id
  }
  return { desktop, navigate, openResearchActions, setOpenResearchActions }
}
