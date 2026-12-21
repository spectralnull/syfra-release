import { useCallback, useEffect, useState } from 'react'
import { campaignFetch, useCampaignScope, selectAccountMessage } from '../../research/campaignScope'
import type { PaperPortfolio } from './portfolio'
import { setDiagnosticCondition } from '../../diagnostics/client'

export interface PaperFeed {
  portfolio: PaperPortfolio | null
  loading: boolean
  error: string | null
}

export function usePaperPortfolio(): PaperFeed & { refresh: () => void } {
  const scope = useCampaignScope()
  const [state, setState] = useState<PaperFeed>({ portfolio: null, loading: true, error: null })
  const [refreshCount, setRefreshCount] = useState(0)
  const refresh = useCallback(() => setRefreshCount((count) => count + 1), [])
  useEffect(() => {
    if (!scope) return
    const controller = new AbortController()
    let timer: number | undefined
    let pending = false
    async function read() {
      if (document.hidden || pending) return
      window.clearTimeout(timer)
      pending = true
      try {
        const response = await campaignFetch(scope, '/api/strategies/portfolio', {
          signal: controller.signal,
          cache: 'no-store',
        })
        if (!response.ok || !response.headers.get('Content-Type')?.includes('application/json'))
          throw Error()
        const portfolio = (await response.json()) as Partial<PaperPortfolio> | null
        if (
          !portfolio ||
          portfolio.mode !== 'paper' ||
          (portfolio.orders != null && !Array.isArray(portfolio.orders)) ||
          ![
            portfolio.positions,
            portfolio.history,
            portfolio.fills,
            portfolio.trades,
            portfolio.signals,
            portfolio.errors,
          ].every((rows) => rows === null || Array.isArray(rows))
        )
          throw Error()
        if (!controller.signal.aborted) {
          setDiagnosticCondition('paper_portfolio', null)
          const active = [
            'running',
            'pausing',
            'waiting_approval',
            'starting',
            'degraded',
          ].includes(portfolio.status ?? '')
          setDiagnosticCondition(
            'monitor_heartbeat',
            active && portfolio.heartbeatAt && portfolio.stale ? true : null,
          )
          setState({ portfolio: portfolio as PaperPortfolio, loading: false, error: null })
        }
      } catch (failure) {
        if (!controller.signal.aborted) {
          setDiagnosticCondition('paper_portfolio', failure)
          setState((old) => ({
            portfolio: old.portfolio && { ...old.portfolio, stale: true },
            error: 'Paper Monitor snapshot unavailable.',
            loading: false,
          }))
        }
      } finally {
        pending = false
        if (!controller.signal.aborted && !document.hidden) timer = window.setTimeout(read, 5000)
      }
    }
    void read()
    document.addEventListener('visibilitychange', read)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', read)
    }
  }, [scope, refreshCount])
  return scope ? { ...state, refresh } : { portfolio: null, loading: false, error: selectAccountMessage, refresh }
}
