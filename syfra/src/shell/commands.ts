import { desktopIds, parseDesktop, type DesktopId } from '../workspace/desktops'
import { launcherTools, type OpenTarget } from './catalog'

export interface ShellActions {
  open: (target: OpenTarget) => void
  navigate: (desk: DesktopId) => void
  layout: {
    mode: string
    openCount: number
    setLayout: (layout: 'tile' | 'float') => void
    toggleFocus: () => void
    reset: () => void
    save: () => boolean
  } | null
}

const navigationCommands = [
  '/pesquisa',
  ...launcherTools.map((tool) => 'open ' + tool.id),
  'open orders',
  ...desktopIds.map((desk) => 'workspace ' + desk),
]

const windowCommands = [
  ...navigationCommands,
  'layout tile',
  'layout float',
  'layout focus',
  'layout reset',
  'save',
]

export function commands(layout: ShellActions['layout']) {
  return layout ? windowCommands : navigationCommands
}

export function runCommand(raw: string, actions: ShellActions): string {
  const { layout } = actions
  const [name, value, extra] = raw.trim().replace(/^\//, '').toLowerCase().split(/\s+/)
  if (!extra) {
    switch (name) {
      case 'open': {
        if (value === 'orders') {
          actions.open('orders')
          return 'Executions → Orders selected.'
        }
        const id = value === 'portfolio' ? 'positions' : value
        const tool = launcherTools.find((item) => item.id === id)
        if (tool) {
          actions.open(tool.id)
          return tool.name + ' selected.'
        }
        break
      }
      case 'workspace': {
        const desk = parseDesktop(value)
        if (desk) {
          actions.navigate(desk)
          return 'Workspace → ' + desk
        }
        break
      }
      case 'layout':
        if (!layout) return 'No windows in this workspace.'
        if (value === 'reset') {
          layout.reset()
          return 'Default workspace restored.'
        }
        if (value === 'tile' || value === 'float') {
          layout.setLayout(value)
          return 'Layout → ' + value
        }
        if (value === 'focus') {
          if (!layout.openCount) return 'Open a tool to focus it.'
          layout.toggleFocus()
          return 'Focus toggled.'
        }
        break
      case 'save':
        if (!layout) return 'No windows in this workspace.'
        if (!value)
          return layout.save() ? 'Workspace saved locally.' : 'Local storage unavailable.'
        break
    }
  }
  return (
    'Unknown command. Try “' +
    (commands(layout).find((cmd) => cmd.startsWith(name + ' ')) ?? 'open factory') +
    '”.'
  )
}
