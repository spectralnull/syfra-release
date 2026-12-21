export type BybitEnvironment = 'mainnet' | 'testnet'

export interface BybitWallet {
  environment: BybitEnvironment
  equityUsdt: number | null
  checkedAt: string
}

export interface AccountStatus {
  wallet: BybitWallet | null
}

export type AccountCommand =
  | { action: 'connect'; environment: BybitEnvironment; apiKey: string; apiSecret: string }
  | { action: 'refresh' | 'disconnect' }
