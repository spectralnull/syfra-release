import { describe, expect, it, vi } from 'vitest'
import { commands, runCommand, type ShellActions } from '../shell/commands'
import { desktopIds, parseDesktop } from './desktops'

function shell(layout: ShellActions['layout'] = null): ShellActions {
  return { open: vi.fn(), navigate: vi.fn(), layout }
}

describe('workspace navigation', () => {
  it.each(desktopIds)('keeps %s addressable by name, number and tab', (id) => {
    const index = desktopIds.indexOf(id) + 1
    const actions = shell()
    for (const value of [id, String(index), index + ':' + id]) {
      expect(parseDesktop(value)).toBe(id)
      runCommand('workspace ' + value, actions)
      expect(actions.navigate).toHaveBeenLastCalledWith(id)
    }
    expect(actions.open).not.toHaveBeenCalled()
  })

  it('cannot reopen removed tools or select their data with a previous command', () => {
    const actions = shell()
    for (const input of ['open oi', 'open cvd', 'open funding', 'symbol BTCUSDT', 'range 7d', 'resolution 2h']) {
      expect(commands(null)).not.toContain(input)
      expect(runCommand(input, actions)).toMatch(/^Unknown command/)
    }
    expect(actions.navigate).not.toHaveBeenCalled()
    expect(actions.open).not.toHaveBeenCalled()
  })

  it('allows opening other tools from an empty workspace without a layout to mutate', () => {
    const actions = shell()
    for (const command of ['layout reset', 'layout tile', 'layout focus', 'save']) {
      expect(commands(null)).not.toContain(command)
      expect(runCommand(command, actions)).toMatch(/No windows/)
    }
    for (const target of ['actions', 'orders', 'regime']) {
      runCommand('open ' + target, actions)
      expect(actions.open).toHaveBeenLastCalledWith(target)
    }
  })

  it('keeps layout actions in workspaces with windows and checks focus availability', () => {
    const layout = {
      mode: 'tile', openCount: 0, setLayout: vi.fn(), toggleFocus: vi.fn(),
      reset: vi.fn(), save: vi.fn(() => true),
    }
    const actions = shell(layout)
    expect(commands(layout)).toContain('layout focus')
    runCommand('layout focus', actions)
    expect(layout.toggleFocus).not.toHaveBeenCalled()
    layout.openCount = 1
    runCommand('layout focus', actions)
    expect(layout.toggleFocus).toHaveBeenCalledOnce()
    runCommand('layout float', actions)
    expect(layout.setLayout).toHaveBeenCalledWith('float')
    expect(runCommand('save', actions)).toMatch(/saved locally/)
  })
})
