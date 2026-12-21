import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ExecutionSettings } from './ExecutionSettings'
import type { ExecutionFeed } from './useExecution'
import type { LiveAccount } from './contracts'

const account: LiveAccount = {
  id: 'bybit-a', alias: 'Bybit A', venue: 'bybit', environment: 'mainnet', mode: 'observe',
  connected: false, equity: null, available: null, realizedPnl: null, unrealizedPnl: null,
  accountTag: null, lastReconciledMs: null, lastSignalMs: null, error: null, policy: null,
  positions: [], orders: [], fills: [], funding: [], activity: [],
}

function settings(accounts: LiveAccount[], venue: 'bybit' | 'bingx' = 'bybit') {
  const matching = accounts.filter((a) => a.venue === venue)
  const feed = {
    view: { venue, accountId: '' }, accounts: matching, account: matching.length === 1 ? matching[0] : undefined,
    status: { paper: null, live: { accounts, revision: 1, signalVenue: 'bybit', workerHeartbeatMs: null } },
    activeAccounts: accounts.filter((a) => a.mode !== 'observe'), busy: false, readError: '',
  } as ExecutionFeed
  return renderToStaticMarkup(<ExecutionSettings execution={feed} onResearch={() => {}} />)
}

describe('Bybit execution account settings', () => {
  it('offers mainnet onboarding alongside an existing live BingX', () => {
    const bingx: LiveAccount = { ...account, id: 'bingx-a', alias: 'BingX A', venue: 'bingx', mode: 'live' }
    const markup = settings([bingx])
    expect(markup).toContain('Conectar Bybit Mainnet')
    expect(markup).toContain('BingX A')
    expect(markup.match(/type="password"/g)).toHaveLength(2)
    expect(markup).not.toContain('Autorizar execução live')
    expect(settings([bingx], 'bingx')).not.toContain('Conectar Bybit Mainnet')
  })

  it('retains preflight and limits credential replacement to a single observed mainnet account', () => {
    const observed = settings([account])
    expect(observed).toContain('Connect and check account')
    expect(observed).toContain('Atualizar credenciais da Bybit Mainnet')
    expect(observed).not.toContain('Conectar Bybit Mainnet')
    for (const markup of [
      settings([{ ...account, environment: 'testnet' }]),
      settings([{ ...account, mode: 'live' }]),
      settings([{ ...account, mode: 'draining' }]),
      settings([account, { ...account, id: 'legacy' }]),
    ]) {
      expect(markup).not.toContain('Atualizar credenciais da Bybit Mainnet')
      expect(markup).not.toContain('Conectar Bybit Mainnet')
    }
  })

  it('displays the actual key capability when known', () => {
    expect(settings([{ ...account, bybitCanTrade: true }])).toContain('Ordens de derivativos habilitadas')
    expect(settings([{ ...account, bybitCanTrade: false }])).toContain('Sem permissão para ordens de derivativos')
    expect(settings([account])).not.toContain('Permissão da chave')
  })
})
