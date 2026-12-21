import { metric, strategyName } from '../strategies/data/values'
import {
  day,
  strategyKey,
  type Book,
  type Candle,
  type Point,
  type Source,
  type Trade,
  type Value,
} from './model'

export const sum = (values: Value[]) =>
  values.some((v) => v == null) ? null : (values as number[]).reduce((a, b) => a + b, 0)
export const ratio = (n: Value, d: Value, scale = 1) => (n == null || !d ? null : (n / d) * scale)
export function group<T>(items: T[], key: (t: T) => string) {
  const result = new Map<string, T[]>()
  for (const item of items) {
    const k = key(item)
    if (!result.has(k)) result.set(k, [])
    result.get(k)!.push(item)
  }
  return result
}
export function cumulative(rows: Trade[]): Point[] {
  let total = 0,
    known = true
  return rows.flatMap((t) => {
    if (t.closed == null) return []
    if (t.net == null) known = false
    else total += t.net
    return [[t.closed, known ? total : null] as Point]
  })
}
export function performance(rows: Trade[]) {
  const closed = rows.filter((t) => t.closed != null)
  const results = closed.map((t) => t.net).filter((v): v is number => v != null)
  const gains = results.filter((v) => v > 0),
    losses = results.filter((v) => v < 0)
  const positive = sum(gains)!,
    negative = -sum(losses)!
  let value = 0,
    peak = 0,
    dd = 0,
    wins = 0,
    fails = 0,
    run = 0
  for (const result of results) {
    value += result
    peak = Math.max(peak, value)
    dd = Math.max(dd, peak - value)
    run = result > 0 ? Math.max(run, 0) + 1 : result < 0 ? Math.min(0, run) - 1 : 0
    wins = Math.max(wins, run)
    fails = Math.max(fails, -run)
  }
  const count = closed.length,
    complete = results.length === count && count > 0
  return {
    count,
    known: results.length,
    gains,
    losses,
    positive,
    negative,
    net: complete ? value : null,
    dd: complete ? dd : null,
    win: complete ? (gains.length * 100) / count : null,
    pf: complete ? ratio(positive, negative) : null,
    payoff: complete ? ratio(ratio(positive, gains.length), ratio(negative, losses.length)) : null,
    expectancy: complete ? value / count : null,
    wins: complete ? wins : null,
    fails: complete ? fails : null,
  }
}
export function openResults(source: Source) {
  const open = group(
    source.projection.positions.filter((p) => p.status === 'open' && p.strategyId),
    (p) => strategyKey({ strategy: p.strategyId, campaign: p.campaignId, symbol: p.symbol }),
  )
  return JSON.stringify([...open].map(([key, lots]) => [key, sum(lots.map((p) => p.unrealizedPnl))]))
}

export function ranking(book: Pick<Book, 'refs' | 'trades'>, results: string) {
  const refs = new Map(book.refs.map((r) => [strategyKey(r), r]))
  const lots = group(
    book.trades.filter((t) => !!t.strategy),
    strategyKey,
  )
  const open = new Map<string, Value>(JSON.parse(results))
  return [...new Set([...lots.keys(), ...refs.keys()])].map((key) => {
    const rows = lots.get(key) ?? [],
      ref = refs.get(key)
    const info = rows[0] ?? ref!

    return {
      key,
      rows,
      ref,
      symbol: info.symbol,
      id: info.strategy!,
      campaign: info.campaign,
      name: strategyName(info.strategy!, info.symbol),
      stats: performance(rows),
      open: open.has(key) ? open.get(key)! : rows.some((t) => t.closed == null) ? null : 0,
    }
  })
}
export type Rank = ReturnType<typeof ranking>[number]

export function exposure(source: Source) {
  const logical = source.projection.positions.filter((p) => p.status === 'open' && p.kind === 'strategy')
  const venuePositions = source.live ? source.projection.venuePositions ?? source.live.positions : undefined
  const positions = venuePositions
    ? venuePositions.map((p) => {
        const qty = metric(p.quantity),
          price = metric(p.markPrice)
        return {
          symbol: p.symbol,
          side: p.side.toLowerCase(),
          notional: qty != null && price != null && price > 0 ? Math.abs(qty * price) : null,
          margin: metric(p.initialMargin),
        }
      })
    : logical
  const rows = [...group(positions, (p) => p.symbol)]
    .map(([symbol, lots]) => {
      const validSides = lots.every((p) => p.side === 'long' || p.side === 'short')
      const side = (name: string) =>
        validSides ? sum(lots.filter((p) => p.side === name).map((p) => p.notional)) : null
      const long = side('long'),
        short = side('short')
      return {
        symbol,
        long,
        short,
        gross: sum([long, short]),
        net: long != null && short != null ? long - short : null,
      }
    })
    .sort((a, b) => (b.gross ?? 0) - (a.gross ?? 0))
  const gross = sum(rows.map((p) => p.gross))
  return {
    rows,
    gross,
    net: sum(rows.map((p) => p.net)),
    margin: source.projection.wallet
      ? source.projection.wallet.margin
      : source.paper?.reservedMargin ?? sum(positions.map((p) => p.margin)),
    top: ratio(sum(rows.slice(0, 5).map((p) => p.gross)), gross, 100),
    hhi: gross ? rows.reduce((s, p) => s + (p.gross! / gross) ** 2, 0) : null,
    logical,
    netCount: venuePositions?.length ?? null,
    netting: gross ? 100 * (1 - rows.reduce((s, p) => s + Math.abs(p.net!), 0) / gross) : null,
  }
}

function mean(values: number[]) {
  return values.reduce((s, v) => s + v, 0) / values.length
}
function deviation(values: number[]) {
  const avg = mean(values)
  return Math.sqrt(values.reduce((a, v) => a + (v - avg) ** 2, 0) / (values.length - 1))
}
export function drawdown(points: Point[], at: number) {
  const trace: Point[] = [],
    daily = new Map<number, Value>()
  let peak = 0,
    max = 0,
    peakAt = 0,
    squares = 0,
    count = 0,
    first: Value = null
  for (const [time, value] of points) {
    const slot = Math.floor(time / day)
    if (slot < Math.floor(at / day)) daily.set(slot, value)
    if (value == null) {
      trace.push([time, null])
      continue
    }
    first ??= value
    if (value >= peak) {
      peak = value
      peakAt = time
    }
    const dd = peak > 0 ? 100 * (value / peak - 1) : null
    trace.push([time, dd])
    if (dd != null) {
      max = Math.min(max, dd)
      squares += dd * dd
      count++
    }
  }
  const returns: number[] = []
  for (const [slot, v] of daily) {
    const prior = daily.get(slot - 1)
    if (v != null && prior != null && prior > 0) returns.push(v / prior - 1)
  }
  const n = returns.length,
    avg = n ? mean(returns) : null,
    sd = n >= 2 ? deviation(returns) : null
  const downside = n ? Math.sqrt(mean(returns.map((v) => Math.min(v, 0) ** 2))) : null
  const last = points.at(-1),
    span = last ? (last[0] - points[0][0]) / day : 0
  const growth =
    first && last?.[1] != null && span >= 1 && last[1] >= 0 ? (last[1] / first) ** (365 / span) - 1 : null
  const tail = returns.sort((a, b) => a - b).slice(0, Math.ceil(n * 0.05))
  return {
    trace,
    n,
    current: count > 1 ? (trace.at(-1)?.[1] ?? null) : null,
    max: count > 1 ? max : null,
    hours: count > 1 && last?.[1] != null ? (last[0] - peakAt) / 3600000 : null,
    ulcer: count > 1 ? Math.sqrt(squares / count) : null,
    vol: sd != null ? sd * 100 * Math.sqrt(365) : null,
    sharpe: ratio(avg, sd, Math.sqrt(365)),
    sortino: ratio(avg, downside, Math.sqrt(365)),
    calmar: ratio(growth, -max, 100),
    var95: n >= 20 ? -tail.at(-1)! * 100 : null,
    cvar: n >= 20 ? -mean(tail) * 100 : null,
  }
}

// Wilder smoothing starts with the arithmetic mean of the first 14 changes.
function wilder(values: number[]) {
  if (values.length < 14) return []
  const out = [mean(values.slice(0, 14))]
  for (let i = 14; i < values.length; i++) out.push((out.at(-1)! * 13 + values[i]) / 14)
  return out
}
export function indicators(bars: Candle[]) {
  let first = bars.length - 1
  while (first > 0 && bars[first][0] - bars[first - 1][0] === day) first--
  const data = bars.slice(Math.max(0, first)),
    closes = data.map((b) => b[4]),
    n = data.length,
    last = closes.at(-1)
  const sma = (k: number) => (n >= k ? mean(closes.slice(-k)) : null)
  const ret = (k: number) => (last && n > k ? (last / closes[n - 1 - k] - 1) * 100 : null)
  const tr: number[] = [],
    up: number[] = [],
    down: number[] = [],
    moves: number[] = []
  let streak = 0
  for (let i = 1; i < n; i++) {
    const prev = data[i - 1],
      b = data[i],
      a = b[2] - prev[2],
      d = prev[3] - b[3],
      move = b[4] - prev[4]
    up.push(a > d ? Math.max(0, a) : 0)
    down.push(d > a ? Math.max(0, d) : 0)
    moves.push(move)
    tr.push(Math.max(b[2], prev[4]) - Math.min(b[3], prev[4]))
    streak = move > 0 ? Math.max(0, streak) + 1 : move < 0 ? Math.min(0, streak) - 1 : 0
  }
  const positive = wilder(up),
    negative = wilder(down)
  const dx = positive.map((p, i) => (100 * Math.abs(p - negative[i])) / (p + negative[i] || 1))
  const gain = wilder(moves.map((v) => Math.max(0, v))).at(-1) ?? 0
  const loss = wilder(moves.map((v) => Math.max(0, -v))).at(-1) ?? 0
  const distance = last && sma(20) != null ? last - sma(20)! : null
  return {
    n,
    returns30: n >= 31 ? moves.slice(-30).map((v, i) => v / closes[n - 31 + i]) : [],
    last: last ?? null,
    sma50: sma(50),
    sma200: sma(200),
    r5: ret(5),
    r20: ret(20),
    rsi: ratio(gain, gain + loss, 100),
    atr: ratio(distance, wilder(tr).at(-1) ?? null),
    streak: n > 1 ? streak : null,
    adx: wilder(dx).at(-1) ?? null,
    vol: n >= 21 ? deviation(moves.map((v, i) => v / closes[i]).slice(-20)) * 100 * Math.sqrt(365) : null,
  }
}
