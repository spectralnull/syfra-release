import { describe, expect, it } from 'vitest'
import { withRoiExit } from './RoiExitFields'

describe('ROI sobre a margem inicial', () => {
  it('preserva o detector e substitui apenas o bloco de saída', () => {
    const body = 'Preserve o detector escolhido.'
    const mixed = withRoiExit(body, '15', 'LAST', 'mixed')
    expect(mixed).toContain('Para T8 utilize Take Profit de 15% de ROI')
    expect(mixed).toContain('Para T16 preserve exclusivamente a saída temporal')
    const only = withRoiExit(mixed, '7,25', 'MARK', 'only')
    expect(only).toContain('7,25% de ROI bruto sobre a margem inicial da posição pelo preço MARK, sem saída temporal')
    expect(only).not.toContain('T8')
    expect(withRoiExit(only, '', 'LAST', 'both')).toBe(body)
    expect(withRoiExit(body, '8', 'LAST', 'both')).toContain('ou a saída temporal')
  })
})
