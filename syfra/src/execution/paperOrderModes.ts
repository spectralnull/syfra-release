import type { PaperOrderMode } from '../research/contract'

export const paperOrderLabels = {
  market: 'Market Order',
  limit_gtc: 'Limit Order (GTC)',
  chase_once: 'Chase Order único',
  chase_continuous: 'Chase Order contínuo',
} as const satisfies Record<PaperOrderMode, string>

export function paperOrderLabel(mode: string | null) {
  if (mode === 'ioc') return 'IOC'
  return mode && Object.hasOwn(paperOrderLabels, mode)
    ? paperOrderLabels[mode as PaperOrderMode]
    : mode ?? '—'
}
