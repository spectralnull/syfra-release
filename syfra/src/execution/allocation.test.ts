import { describe, expect, it } from 'vitest'
import { decimalText, units, validAmount } from './allocation'

describe('precise account balances and ticket inputs', () => {
  it('compares calculated margin and exposures at their published precision', () => {
    expect(units('4.9999999999999999999999999999')! < units('5')!).toBe(true)
    expect(units('2E-9')).toBe(units('0.000000002'))
    expect(units('1.20e+3')).toBe(units('1200'))
    expect(decimalText('2.0E-8')).toBe('0.00000002')
    expect(units('0E-64')).toBe(0n)
    expect(units(undefined)).toBeNull()
  })
  it('accepts explicit zero only for balance allocations and preserves worker input precision', () => {
    expect(validAmount('0', 'allocation')).toBe(true)
    expect(validAmount('0', 'order')).toBe(false)
    expect(validAmount('0.000000000000000001', 'order')).toBe(true)
    expect(validAmount('0.000000000000000001', 'allocation')).toBe(false)
    for (const input of ['0.0000000000000000001', '1e-8', '-1', 'NaN', '1,33', '0.1x', '', null])
      expect(validAmount(input, 'order')).toBe(false)
  })
})
