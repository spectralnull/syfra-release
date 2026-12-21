import { currentCatalog } from '../execution/BingxCoverage'
import type { BingxCatalog, BingxEnvironment, LiveAccount } from '../execution/contracts'
import type { ExecutionView } from '../execution/useExecution'
import type { StrategyFeed } from './data'

export type ResearchCoverage = {
  label: string
  notice: string | null
  catalog: BingxCatalog | null
}

export function researchCoverage(
  mode: StrategyFeed['mode'],
  venue: ExecutionView['venue'],
  account: Pick<LiveAccount, 'venue' | 'environment'> | undefined,
  catalogs: Partial<Record<BingxEnvironment, BingxCatalog>> | undefined,
  readFailed: boolean,
): ResearchCoverage | null {
  if (mode !== 'local' || venue !== 'bingx') return null
  if (account?.venue !== 'bingx' || account.environment === 'testnet')
    return { label: 'BingX', notice: readFailed ? 'Conta indisponível' : 'Selecione uma conta BingX', catalog: null }
  const env = account.environment
  const label = env === 'vst' ? 'BingX VST' : 'BingX Mainnet'
  const catalog = catalogs?.[env]
  if (readFailed || catalog?.environment !== env || catalog.status === 'unavailable' || !catalog.updatedAtMs)
    return { label, notice: 'Catálogo indisponível', catalog: null }
  if (!currentCatalog(catalog))
    return { label, notice: 'Catálogo vencido', catalog: null }
  return { label, notice: null, catalog }
}

export function contractListing(catalog: BingxCatalog, symbol: string) {
  const pair = catalog.pairs[symbol]
  if (pair) return { state: 'paired' as const, label: 'Com par', detail: pair }
  const reason = catalog.excluded[symbol]
  if (reason)
    return {
      state: 'excluded' as const,
      label: 'Excluído',
      detail: reason === 'No exact BingX USDT-M listing.' ? 'Sem contrato USDT-M equivalente.' : reason,
    }
  return { state: 'unknown' as const, label: 'Sem registro', detail: 'Contrato sem registro no catálogo.' }
}
