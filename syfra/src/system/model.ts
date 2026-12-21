import type { PositionProjection } from '../flow/positions/types'
import type { LiveAccount } from '../execution/contracts'
import type { PaperPortfolio } from '../strategies/data/portfolio'

export const day = 86_400_000
export const frames: Record<number, string> = {
  1: '1m',
  5: '5m',
  15: '15m',
  30: '30m',
  60: '1h',
  120: '2h',
  240: '4h',
  1440: '1D',
}
export type Value = number | null
export type Point = [number, Value]
export type Candle = [number, number, number, number, number]
export interface Trade {
  roi?: import('../execution/RoiTarget').RoiTarget
  exitDueMs?: number | null
  id: string
  strategy: string | null
  campaign: string | null
  symbol: string
  origin: string
  signalSymbol?: string
  gross?: Value
  side: string
  opened: number
  closed: Value
  qty: Value
  entry: Value
  entryGapBps?: number
  exit: Value
  fee: Value
  funding: Value
  net: Value
  reason: string | null
  risk: Value
}
export interface Fill {
  id: string
  symbol: string
  trade: string
  time: number
  price: number
  qty: number
  kind: 'open' | 'add' | 'reduce' | 'close'
  fee: Value
  pnl: Value
}
export interface Reference {
  source?: 'bybit' | 'bingx'
  strategy: string
  campaign: string
  symbol: string
  metadataOnly?: boolean
  version: string | null
  minutes: Value
  pf: Value
  dd: Value
  trades: Value
  start: Value
  end: Value
  capital: Value
  result: Value
}
interface CapitalStream {
  since: Value
  through: Value
  issue?: string
  complete: boolean
  count: number
  total: Value
}
export interface Capital {
  streams: Record<'futures' | 'deposit' | 'withdrawal', CapitalStream>
  items: {
    kind: 'deposit' | 'withdrawal' | 'transfer-in' | 'transfer-out'
    amount: string
    at: number
    known: number
  }[]
  count: number
  account?: NonNullable<import('./Health').HealthReport['prospective']>['account'] | null
}
export interface SignalContext {
  total: number
  state: string
  catalog?: number
  btc?: number[]
  rows: { symbol: string; closes: number[]; through: Value; funding: Value; event: Value; received: Value }[]
}
export interface Book {
  context?: SignalContext
  capital?: Capital | { issue: string } | null
  health?: import('./Health').HealthReport
  version: string
  trades: Trade[]
  equity: Point[]
  refs: Reference[]
  missing: number
  divergent: boolean
  stops: Value
  costs: { origin: string; volume: Value; fee: Value; funding: Value; net: Value }[]
  today: Value
  rolling: Value
}
export interface Source {
  scope: string
  wallet: string
  replay: boolean
  at: number
  since: number
  label: string
  projection: PositionProjection
  live?: LiveAccount
  paper?: PaperPortfolio
}
export type Filter = { symbol: string; origin: string; key: string }
export const emptyFilter: Filter = { symbol: '', origin: '', key: '' }
export function signalVenue(source: Source) {
  return source.live?.venue ?? source.paper?.stockUniverse?.source ?? 'bybit'
}
// Health retains the Factory symbol when no equivalent execution instrument
// is mapped. Never guess a native contract by stripping a lot multiplier.
export function executionSymbol(source: Source, symbol: string) {
  if (source.paper?.stockUniverse) return source.paper.stockUniverse.symbols.includes(symbol)
  return source.live?.venue !== 'bingx' || symbol.endsWith('-USDT')
}
export const strategyKey = (t: Pick<Trade, 'campaign' | 'strategy' | 'symbol'>) =>
  JSON.stringify([t.campaign, t.strategy, t.symbol])
export function matches(t: Trade, f: Filter) {
  return (
    (!f.origin || t.origin === f.origin) &&
    (!f.symbol || t.symbol === f.symbol) &&
    (!f.key || strategyKey(t) === f.key)
  )
}
