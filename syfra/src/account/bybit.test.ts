import { createHmac } from 'node:crypto'
import { describe, expect, it, vi } from 'vitest'
import { createAccountSession, parseAccountCommand } from './bybit'

const credentials = {
  action: 'connect',
  environment: 'testnet',
  apiKey: 'fixture-key',
  apiSecret: 'fixture-secret',
} as const
function success(equity: string) {
  return Response.json({
    retCode: 0,
    result: {
      list: [{ accountType: 'UNIFIED', totalEquity: '12500', coin: [{ coin: 'USDT', equity }] }],
    },
  })
}

describe('Bybit account session', () => {
  it('signs a read-only wallet query and exposes only USDT equity and metadata', async () => {
    const request = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(success('928.42'))
      .mockResolvedValueOnce(success(''))
    const session = createAccountSession(request)
    expect(session.status().wallet).toBeNull()
    expect(request).not.toHaveBeenCalled()
    expect((await session.apply(credentials)).wallet?.equityUsdt).toBe(928.42)
    const [url, options] = request.mock.calls[0]
    expect(url).toBe(
      'https://api-testnet.bybit.com/v5/account/wallet-balance?accountType=UNIFIED&coin=USDT',
    )
    const headers = new Headers(options?.headers)
    const payload =
      headers.get('X-BAPI-TIMESTAMP') + credentials.apiKey + '5000accountType=UNIFIED&coin=USDT'
    expect(headers.get('X-BAPI-SIGN')).toBe(
      createHmac('sha256', credentials.apiSecret).update(payload).digest('hex'),
    )
    expect(JSON.stringify(session.status())).not.toContain('fixture-')
    expect((await session.apply({ action: 'refresh' })).wallet?.equityUsdt).toBeNull()
    await session.apply({ action: 'disconnect' })
    expect(session.status().wallet).toBeNull()
    await expect(session.apply({ action: 'refresh' })).rejects.toMatchObject({ status: 409 })
  })

  it('keeps a delayed wallet response from reopening a disconnected session', async () => {
    let resolve!: (response: Response) => void
    const session = createAccountSession(
      () =>
        new Promise<Response>((done) => {
          resolve = done
        }),
    )
    const opening = session.apply(credentials)
    await session.apply({ action: 'disconnect' })
    resolve(success('1000'))
    await expect(opening).rejects.toMatchObject({ status: 409 })
    expect(session.status().wallet).toBeNull()
  })

  it('rejects untrusted hosts and hides upstream diagnostics and credentials', async () => {
    expect(() =>
      parseAccountCommand({ ...credentials, environment: 'http://example.com' }),
    ).toThrow()
    const session = createAccountSession(async () =>
      Response.json({ retCode: 10003, retMsg: 'sensitive debug info' }),
    )
    const failure = await session.apply(credentials).catch((error) => error)
    expect(failure.message).toContain('10003')
    expect(failure.message).not.toContain('sensitive')
    expect(session.status().wallet).toBeNull()
  })
})
