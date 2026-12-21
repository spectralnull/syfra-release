// Server-side only. The shared paper ledger is independent of this account session.
import { createHmac } from 'node:crypto'
import type { AccountCommand, AccountStatus, BybitWallet } from './types'

type Connection = Extract<AccountCommand, { action: 'connect' }>
const endpoints = { mainnet: 'https://api.bybit.com', testnet: 'https://api-testnet.bybit.com' }
const query = 'accountType=UNIFIED&coin=USDT'

export class AccountError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message)
  }
}

export function parseAccountCommand(value: unknown): AccountCommand {
  if (!value || typeof value !== 'object') throw new AccountError(400, 'Invalid account command.')
  const command = value as Record<string, unknown>
  if (command.action === 'refresh' || command.action === 'disconnect')
    return { action: command.action }
  const validCredential = (field: unknown): field is string =>
    typeof field === 'string' && /^[\x21-\x7e]{1,256}$/.test(field)
  if (
    command.action !== 'connect' ||
    (command.environment !== 'mainnet' && command.environment !== 'testnet') ||
    !validCredential(command.apiKey) ||
    !validCredential(command.apiSecret)
  )
    throw new AccountError(400, 'Choose an environment and enter the HMAC key and secret.')
  return {
    action: 'connect',
    environment: command.environment,
    apiKey: command.apiKey,
    apiSecret: command.apiSecret,
  }
}

async function readWallet(connection: Connection, request: typeof fetch): Promise<BybitWallet> {
  const timestamp = String(Date.now())
  const windowMs = '5000'
  const signature = createHmac('sha256', connection.apiSecret)
    .update(timestamp + connection.apiKey + windowMs + query)
    .digest('hex')
  let response: Response
  try {
    response = await request(
      endpoints[connection.environment] + '/v5/account/wallet-balance?' + query,
      {
        headers: {
          'X-BAPI-API-KEY': connection.apiKey,
          'X-BAPI-TIMESTAMP': timestamp,
          'X-BAPI-RECV-WINDOW': windowMs,
          'X-BAPI-SIGN': signature,
        },
        redirect: 'error',
        signal: AbortSignal.timeout(8000),
      },
    )
  } catch {
    throw new AccountError(502, 'Bybit did not respond. Check connectivity and try again.')
  }
  if (!response.ok)
    throw new AccountError(502, 'Bybit wallet request returned HTTP ' + response.status + '.')
  const data = await response.json().catch(() => null)
  if (typeof data?.retCode !== 'number') throw new AccountError(502, 'Unreadable Bybit response.')
  if (data.retCode !== 0) {
    const hint =
      data.retCode === 10002
        ? 'Check the local clock.'
        : 'Check the key, environment and wallet permissions.'
    throw new AccountError(422, 'Bybit rejected the request (' + data.retCode + '). ' + hint)
  }
  const accounts: unknown = data.result?.list
  const wallet =
    Array.isArray(accounts) && accounts.find((account) => account?.accountType === 'UNIFIED')
  if (!wallet || !Array.isArray(wallet.coin))
    throw new AccountError(502, 'Unified wallet data unavailable.')
  const asset = wallet.coin.find((item: { coin?: string } | null) => item?.coin === 'USDT')
  const equity =
    typeof asset?.equity === 'string' && asset.equity.trim() ? Number(asset.equity) : NaN
  return {
    environment: connection.environment,
    equityUsdt: Number.isFinite(equity) ? equity : null,
    checkedAt: new Date().toISOString(),
  }
}

export function createAccountSession(request: typeof fetch = fetch) {
  let connection: Connection | null = null
  let wallet: BybitWallet | null = null
  let revision = 0
  const status = (): AccountStatus => ({ wallet })

  async function apply(command: AccountCommand) {
    const current = ++revision
    if (command.action === 'disconnect') {
      connection = null
      wallet = null
    } else {
      const credentials = command.action === 'connect' ? command : connection
      if (!credentials) throw new AccountError(409, 'Connect a Bybit account first.')
      const updated = await readWallet(credentials, request)
      if (current !== revision)
        throw new AccountError(409, 'The account session changed. Reopen settings.')
      connection = credentials
      wallet = updated
    }
    return status()
  }

  return { status, apply }
}
