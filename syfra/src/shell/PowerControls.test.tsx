import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { isPowerSnapshot, PowerConfirmation, PowerControls } from './PowerControls'

const snapshot = { on: true, incomplete: false, services: 6, jobs: 1, revision: 'a'.repeat(64),
  targets: { control: 1, factory: 1, monitor: 1, execution: 2, timer: 1, catalog: 0 } }

describe('controle geral na barra de ferramentas', () => {
  it('mantém ambos os botões indisponíveis sem um estado confirmado', () => {
    const html = renderToStaticMarkup(<PowerControls liveAccounts={0} />)
    expect(html.match(/disabled=""/g)).toHaveLength(2)
    expect(html.match(/aria-haspopup="dialog"/g)).toHaveLength(2)
    expect(isPowerSnapshot(snapshot)).toBe(true)
    for (const value of [null, {}, { ...snapshot, revision: 3 }, { ...snapshot, services: -1 },
      { ...snapshot, targets: { monitor: 1 } }]) expect(isPowerSnapshot(value)).toBe(false)
  })
  it('explica as consequências e exige confirmação em cada uma das três ações', () => {
    for (const action of ['start', 'stop', 'restart'] as const) {
      const confirm = vi.fn()
      const html = renderToStaticMarkup(<PowerConfirmation review={{ action, snapshot }}
        liveAccounts={1} onClose={vi.fn()} onConfirm={confirm} />)
      expect(html).toContain('aria-modal="true"')
      expect(html).toContain('Cancelar')
      expect(html).toContain('Executores live')
      expect(html).toContain('data-power="' + action + '"')
      if (action !== 'start') expect(html).toContain('continuar abertas')
      if (action !== 'stop') expect(html).toContain('continuarão pausadas')
      expect(confirm).not.toHaveBeenCalled()
    }
  })
})
