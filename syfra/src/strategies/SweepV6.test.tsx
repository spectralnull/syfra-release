import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { ResearchProfileDetails } from '../research/ResearchReceipt'
import { isRecord } from '../research/session'
import { sweepV6Preset } from '../research/contract'
import { normalizeSnapshot } from './data/normalize'
import { sweepV6BingxExample, sweepV6Example } from '../research/example'

const requestId = '9ae01259-d731-4c07-aa57-167e2eb9a371'
const record = {
  requestId, text: 'Sweep V6-A', status: 'accepted', version: 1, message: 'ok',
  receipt: { requestId, revision: 1, campaignId: 'fixture' },
  target: { venue: 'paper', accountId: '00-paper-wallet' },
  profile: { preset: sweepV6Preset, intent: 'start_research_and_paper', venue: 'bybit_linear',
    symbolUniverse: 'listed_crypto_usdt_perpetuals', initialCapitalUsdt: 1000,
    minProfitFactorExclusive: 1.2, maxDrawdownPctInclusive: 20, factoryCpuCores: 3,
    paperExecution: { entryMode: 'market', exitMode: 'market' }, sweepExits: 'all', observeV6B: true },
} as const

it('keeps independent exits, observational memory and no floor explicit in the receipt', () => {
  expect(isRecord(record)).toBe(true)
  const text = renderToStaticMarkup(<ResearchProfileDetails record={record} />)
  for (const content of [text, sweepV6BingxExample, sweepV6Example]) {
    expect(content).toContain('Sweep V6-A')
    expect(content).not.toMatch(/\bv5\b|comparar|pareadas/i)
  }
  for (const fragment of ['Sem piso', 'T8, T16 e 3R', 'Somente observação']) expect(text).toContain(fragment)
  for (const change of [{ minClosedTrades: 0 }, { observeV6B: 1 }, { timeframe: '2h' }, { technicalSearch: {} }])
    expect(isRecord({ ...record, profile: { ...record.profile, ...change } })).toBe(false)
  expect(isRecord({ ...record, target: { venue: 'bingx', accountId: 'desk' } })).toBe(false)
})

it('reports the 1× default separately from Paper and respects explicit historical overrides', () => {
  const profile = { ...record.profile, paperExecution: { ...record.profile.paperExecution, leverage: 10 } }
  const receipt = { ...record.receipt, defaultBacktestLeverage: 1 } as const
  expect(isRecord({ ...record, profile, receipt })).toBe(true)
  expect(isRecord({ ...record, profile, receipt: { ...receipt, defaultBacktestLeverage: 10 } })).toBe(false)
  const html = renderToStaticMarkup(<ResearchProfileDetails record={{ ...record, profile, receipt }} />)
  expect(html).toContain('Alavancagem do Factory</dt><dd>1× · padrão')
  expect(html).toContain('Alavancagem do Monitor Paper</dt><dd>10×')
  const previous = renderToStaticMarkup(<ResearchProfileDetails record={{ ...record, profile }} />)
  expect(previous).toContain('10× · perfil Paper anterior')
  const fixed = renderToStaticMarkup(<ResearchProfileDetails record={{ ...record, profile: {
    ...profile, sweepExits: 'timed', backtestSizing: 'available_equity',
    backtestLeverage: { mode: 'fixed_leverage', multiplier: 5, source: 'a'.repeat(64) },
  } }} />)
  expect(fixed).toContain('5× fixa')
  expect(fixed).not.toContain('1× · padrão')
})

it('ignores legacy paired reports while preserving all requested exits', () => {
  const snapshot = normalizeSnapshot({ campaign_id: 'fixture', status: 'running', updated_at: new Date().toISOString(),
    approved: [], profile: { research_profile: record.profile, exits: ['T8','T16','sweep_wick_3r'] },
    active_symbols: ['ABCUSDT'], sweep_comparison: { contracts: { ABCUSDT: {} } } }, {})
  expect(snapshot.testing.map(t => t.holdBars)).toEqual([8, 16, null])
  expect(snapshot).not.toHaveProperty('sweepComparison')
  expect(snapshot).not.toHaveProperty('contractResults')
})
