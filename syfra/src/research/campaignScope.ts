import { createContext, useContext } from 'react'
import type { ResearchTarget } from './contract'

/** A live selection is unusable until the account and its environment are known. */
export function campaignScope(target: ResearchTarget): string | null {
  if (target.venue === 'paper') return 'paper'
  if (!target.accountId || !target.environment) return null
  return [target.venue, target.environment, target.accountId].join('/')
}

export const CampaignScopeContext = createContext<string | null>('paper')
export const useCampaignScope = () => useContext(CampaignScopeContext)
export const selectAccountMessage = 'Selecione uma conta live em Settings para consultar sua campanha.'

export function campaignFetch(scope: string | null, url: string, init: RequestInit) {
  if (!scope) return Promise.reject(new Error(selectAccountMessage))
  const headers = new Headers(init.headers)
  headers.set('X-Syfra-Campaign-Scope', scope)
  return fetch(url, { ...init, headers })
}
