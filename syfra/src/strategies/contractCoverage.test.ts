import { describe, expect, it } from 'vitest'
import type { BingxCatalog } from '../execution/contracts'
import { contractListing, researchCoverage } from './contractCoverage'

const account = { venue: 'bingx', environment: 'mainnet' } as const
const catalog: BingxCatalog = {
  environment: 'mainnet', status: 'ready', updatedAtMs: 1, expiresAtMs: 8_000_000_000_000,
  nextRefreshMs: null, lastError: null, bybitCount: 3, bingxCount: 2, intersectionCount: 1,
  symbols: ['BTCUSDT'], pairs: { BTCUSDT: 'BTC-USDT' },
  excluded: { TUSDT: 'No exact BingX USDT-M listing.' },
}

describe('current BingX contract coverage in Research', () => {
  it('uses the selected account environment only for local research', () => {
    const catalogs = { mainnet: catalog }
    expect(researchCoverage('local', 'bingx', account, catalogs, false)?.catalog).toBe(catalog)
    expect(researchCoverage('local', 'bingx', { ...account, environment: 'vst' }, catalogs, false)?.catalog).toBeNull()
    expect(researchCoverage('local', 'bingx', undefined, catalogs, false)?.notice).toMatch(/Selecione/)
    expect(researchCoverage('replay', 'bingx', account, catalogs, false)).toBeNull()
    for (const venue of ['paper', 'bybit'] as const)
      expect(researchCoverage('local', venue, undefined, catalogs, false)).toBeNull()
  })

  it('withholds coverage when data expires or the execution service cannot confirm it', () => {
    for (const data of [{ ...catalog, expiresAtMs: 1 }, { ...catalog, status: 'stale' as const }]) {
      const result = researchCoverage('local', 'bingx', account, { mainnet: data }, false)
      expect(result).toMatchObject({ notice: 'Catálogo vencido', catalog: null })
    }
    expect(researchCoverage('local', 'bingx', account, { mainnet: catalog }, true)?.notice).toBe('Catálogo indisponível')
  })

  it('distinguishes exact pairs, recorded exclusions and symbols absent from the snapshot', () => {
    expect(contractListing(catalog, 'BTCUSDT')).toMatchObject({ state: 'paired', detail: 'BTC-USDT' })
    expect(contractListing(catalog, 'TUSDT')).toMatchObject({ state: 'excluded', detail: 'Sem contrato USDT-M equivalente.' })
    expect(contractListing(catalog, 'UNKNOWN')).toMatchObject({ state: 'unknown' })
  })
})
