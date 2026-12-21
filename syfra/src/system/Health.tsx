import { useState } from 'react'
import type { Rank } from './analytics'
import type { Source, Value } from './model'
import { fmt, Head, Metrics, money, Note, stamp, Table, Trace } from './ui'

interface Stats {
  count: number
  known: number
  net: Value
  win: Value
  pf: Value
  expectancy: Value
  peak: Value
  dd: Value
  maxDD: Value
  streak: Value
  fees: Value
  funding: Value
}
export interface Member {
  id: string
  strategy: string
  symbol: string
  state: string
  inactive?: boolean
  blocked: boolean
  proposed: boolean
  since: number
  at: number
  reasons: string[]
  data: string[]
  causes: string[]
  returnReady: boolean
  full: Stats
  recent: Stats
  period: Stats
  open: Value
  realized: Value
  withoutBest: Value
  lastClose: Value
  lastSignal: Value
  signalCount: number
  ref: {
    version: string | null
    source: string
    pf: Value
    minutes: Value
    trades: Value
    start?: string
    end?: string
    model: string
  }
}
interface Transition {
  strategy: string
  event: string
  time: number
  state: string
  previous?: string
  reasons?: string[]
  version: number
  identity?: string
  applied: boolean
}
type Balance = Record<
  | 'equity'
  | 'cash'
  | 'margin'
  | 'peakMargin'
  | 'free'
  | 'dd'
  | 'ddPct'
  | 'fees'
  | 'funding'
  | 'trades'
  | 'entries'
  | 'open'
  | 'pf'
  | 'expectancy',
  Value
> &
  Partial<Record<'adjustedDD' | 'adjustedMaxDD' | 'returnPct', Value>>
interface Population {
  strategy: string
  source: string
  venue: boolean | null
  tracked: boolean
  attributed: boolean
  mature: boolean
}
interface Portfolio {
  mode: 'replay' | 'observed' | 'prospective'
  service?: {
    state: string
    heartbeat: Value
    age: Value
    sampled: Value
    started: Value
    lag: Value
    errors: Value
    passiveErrors: Value
    dropped: Value
    writerErrors: Value
    writerAge: Value
    pending: Value
    unlinked: Value
    mode?: string
  }
  coverage?: {
    expected: number
    received: number
    recovered: number
    missing: number
    decisions: number
    depth: number
    exitsExpected: number
    exitsCovered: number
    refused: Record<string, number>
    receipts: {
      receipt: string
      strategy: string
      available: number
      depth: number
      exit: boolean
      outcome?: { category: string; outcome: string }
    }[]
  }
  account?: {
    since: number
    through: number
    nominal: Value
    dd: Value
    maxDD: Value
    flow: Value
    today: Value
    returnPct: Value
    adjustedDD: Value
    adjustedMaxDD: Value
    adjustedPeak: Value
    issue?: string
  }
  curve?: {
    at: number
    receipt: string
    kind: string
    a: number
    b: number
    source?: string
    reasonA?: string
    reasonB?: string
  }[]
  segments?: { at: number; reason: string; t0?: number; revision: string }[]
  excludedFrom?: number
  unfilled?: number
  model?: string
  protocol?: string
  dedicated?: Value
  at?: number
  sizing?: number
  additional?: number
  floating?: number
  residual?: number
  suspended?: string[]
  suggested?: number
  applied?: number
  uncertain?: { at: number; receipt: string; reason: string }
  issue?: string
  signals: number
  matched: number
  refused?: { spread?: number; depth?: number }
  since?: number
  slots?: number
  initial?: number
  original?: Balance
  shadow?: Balance
  delta?: Balance
  extra?: number
  avoided?: number
  sacrificed?: number
  first?: { at: number; strategy: string; original: string | null; shadow: string | null }
}
export interface HealthReport {
  research?: { requestId: string; received: number } | null
  observation?: { started: number; sampled: number; gaps: number; captured: number; unknown: number }
  portfolio?: Portfolio
  fixed?: Portfolio
  prospective?: Portfolio
  population?: Population[]
  risk: {
    campaign: string
    at: number
    reconciled: Value
    dailyLoss: Value
    walletDD: Value
    walletLoss: Value
    gross: Value
    campaignResult: Value
    peak: Value
    mode: string
    version: number
    elapsedMs: number
    reasons: string[]
    unassigned: Value
    policy: Record<string, number>
  }
  items: Member[]
  events: Transition[]
  signals: {
    strategy: string
    identity: string
    time: number
    bar: number
    kind: string
    exitAt?: number
    netBeforeFunding: Value
    observedNet?: Value
    side: string
    version: number
    applied: boolean
    proposed: boolean
    delay: number
    spreadBps: Value
    fillDelay?: number
    entryGapBps?: number
    decision?: string
    market?: string
    reasons: string[]
  }[]
}
const balances: [keyof Balance, string][] = [
  ['equity', 'Equity · USDT'],
  ['ddPct', 'Max DD · % / Δ p.p.'],
  ['dd', 'Max DD · USDT'],
  ['pf', 'Profit factor'],
  ['expectancy', 'Expectancy · USDT'],
  ['trades', 'Closed trades'],
  ['entries', 'Entries'],
  ['open', 'Open'],
  ['fees', 'Fees · USDT'],
  ['funding', 'Funding · USDT'],
  ['cash', 'Cash · USDT'],
  ['margin', 'Margin · USDT'],
  ['peakMargin', 'Peak margin · USDT'],
  ['free', 'Available · USDT'],
]
function Collection({ data }: { data: Portfolio }) {
  const { service: s, coverage: c, segments, curve } = data
  const [index, pick] = useState(-1)
  const point = curve?.[index]
  return (
    <>
      {s && (
        <Note>
          Observe · {s.state} · {s.mode ?? 'N/A'} · since {stamp(s.started)} UTC · heartbeat{' '}
          {stamp(s.heartbeat)} · age {fmt(s.age, ' ms')} · lag {fmt(s.lag, ' ms')} · writer age{' '}
          {fmt(s.writerAge, ' ms')} · errors {fmt(s.errors)} / writer {fmt(s.writerErrors)} / public{' '}
          {fmt(s.passiveErrors)} · dropped {fmt(s.dropped)} · pending {fmt(s.pending)} · unlinked fills{' '}
          {fmt(s.unlinked)}
        </Note>
      )}
      <Head note={data.model ?? 'Awaiting baseline'}>Economic T0 · {stamp(data.since)} UTC</Head>
      {data.model === 'health.fixed.v1' ? (
        <Note>Fixed observed lots · net at final closes · pre-T0 trades excluded · {fmt(data.unfilled)} unpaired decisions.
          No redistribution of released margin. Only executed Monitor lots are compared.</Note>
      ) : <Note>
        Real account {fmt(data.account?.nominal, ' USDT')} · Monitor allocation {fmt(data.dedicated, ' USDT')}{' '}
        · subscription {stamp(data.excludedFrom)} · pre-T0 history excluded · independent segments{' '}
        {segments?.length ?? 'N/A'}
      </Note>}
      {segments && segments.length > 1 && (
        <Table
          items={segments}
          headers={['Change UTC', 'Reason', 'Base UTC', 'Revision']}
          cells={(s) => [stamp(s.at), s.reason, stamp(s.t0), s.revision.slice(0, 12)]}
        />
      )}
      {c && (
        <>
          <Head note={c.expected ? c.received + '/' + c.expected + ' receipts' : 'Waiting for opportunities'}>
            Collection coverage
          </Head>
          <Note>
            Missing {c.missing} · recovered books {c.recovered} · decisions {c.decisions}/{c.expected} ·
            executor depth {c.depth}/{c.expected} · timer exits {c.exitsCovered}/{c.exitsExpected} · spread{' '}
            {c.refused.spread ?? 0} · depth refusals {c.refused.depth ?? 0} · expired {c.refused.expired ?? 0}
          </Note>
          {c.receipts.length > 0 && (
            <details>
              <summary>Receipt audit · latest {c.receipts.length}</summary>
              <Table
                items={c.receipts}
                headers={['Available UTC', 'Receipt', 'Variant', 'Depth reads', 'Decision']}
                cells={(r) => [
                  stamp(r.available),
                  <span title={r.receipt}>{r.receipt.slice(0, 12)}</span>,
                  r.strategy ?? 'N/A',
                  r.depth,
                  r.outcome?.outcome ?? 'N/A',
                ]}
              />
            </details>
          )}
        </>
      )}
      {data.at && (
        <Note>
          Valid through {stamp(data.at)} UTC ·{' '}
          {fmt(data.since == null ? null : (data.at - data.since) / 1000, ' s')} · {data.matched}/
          {data.signals} compared · suggested {fmt(data.suggested)} · applied {fmt(data.applied)} {data.model !== 'health.fixed.v1' && ' · suspended ' + (data.suspended?.join(', ') || 'none')}
        </Note>
      )}
      {data.uncertain && (
        <Note>
          First uncertainty · {stamp(data.uncertain.at)} UTC · {data.uncertain.receipt?.slice(0, 12)} ·{' '}
          {data.uncertain.reason}. Values below cover the valid prefix only.
        </Note>
      )}
      {curve && curve.length > 1 && (
        <>
          <Head note="USDT · select a point">Simulated equity A · original</Head>
          <Trace points={curve.map((p) => [p.at, p.a])} active={index} pick={pick} />
          <Head note={'latest ' + curve.length + ' events'}>Simulated equity B · Health</Head>
          <Trace points={curve.map((p) => [p.at, p.b])} active={index} pick={pick} />
          {point && (
            <Note>
              {stamp(point.at)} UTC · {point.kind} · {point.source ?? 'model'} · {point.receipt} · A{' '}
              {fmt(point.a)} {point.reasonA} · B {fmt(point.b)} {point.reasonB}
            </Note>
          )}
        </>
      )}
    </>
  )
}
function Members({ rows }: { rows: Population[] }) {
  const count = (k: keyof Population) => rows.filter((r) => r[k]).length
  const flag = (v: boolean | null) => (v == null ? 'N/A' : v ? 'yes' : 'no')
  return (
    <details>
      <summary>
        Factory {rows.length} · venue {rows.some((r) => r.venue == null) ? 'N/A' : count('venue')} · tracked{' '}
        {count('tracked')} · attributed {count('attributed')} · mature {count('mature')} ·{' '}
        {new Set(rows.map((r) => r.strategy)).size} variants · {new Set(rows.map((r) => r.source)).size}{' '}
        contracts
      </summary>
      <Table
        items={rows}
        headers={['Factory variant', 'Source', 'Listed', 'Tracked', 'Trades', 'Mature']}
        cells={(r) => [
          r.strategy,
          r.source,
          flag(r.venue),
          flag(r.tracked),
          flag(r.attributed),
          flag(r.mature),
        ]}
      />
    </details>
  )
}

export function ShadowPortfolio({
  data: history,
  prospective,
  fixed: lots,
}: {
  data: Portfolio
  fixed?: Portfolio
  prospective?: Portfolio
}) {
  const [mode, choose] = useState('history')
  const data = mode === 'fixed' && lots ? lots : mode === 'future' && prospective ? prospective : history
  const { original, shadow, delta, first } = data
  const forward = data.mode === 'prospective'
  const fixed = data.model === 'health.fixed.v1'
  return (
    <details>
      <summary>
        Shadow Portfolio · simulated · {data.matched}/{data.signals} matched ·{' '}
        {data.issue
          ? 'N/A'
          : 'Δ equity ' + fmt(delta?.equity, ' USDT') + ' · Δ DD ' + fmt(delta?.ddPct, ' p.p.')}
      </summary>
      {prospective && (
        <div className="sys-tools">
          <button aria-pressed={!forward} onClick={() => choose('history')}>
            Historical Replay
          </button>
          <button aria-pressed={forward && data === prospective} onClick={() => choose('future')}>
            Prospective Shadow
          </button>
          {lots && <button aria-pressed={data === lots} onClick={() => choose('fixed')}>
            Prospective · fixed lots
          </button>}
        </div>
      )}
      {forward ? (
        <Collection data={data} />
      ) : (
        <Head note={stamp(data.since) + ' UTC'}>
          {data.mode === 'replay' ? 'From subscription · reconstructed Health' : 'From first observed signal'}
        </Head>
      )}
      {data.refused && (
        <Note>
          Recorded refusals · spread {data.refused.spread ?? 0} · depth {data.refused.depth ?? 0}. Depth
          depends on order size.
        </Note>
      )}
      {!original || !shadow || !delta ? (
        <Note>{data.issue ?? 'Comparison unavailable'} · N/A. Missing observations are never zero.</Note>
      ) : (
        <>
          <Note>
            Paired simulations · {fmt(data.initial)} USDT each · {fmt(data.slots)} slots · sampled drawdown.
            {fixed ? 'Ledger costs included in net.' : forward
              ? 'Common depth model · mandate flows only.'
              : 'Observed fills are limited to the recorded lot. Wallet transfers are excluded.'}
          </Note>
          <Table
            items={
              fixed ? balances.filter(([key]) => !['entries', 'open', 'cash', 'margin', 'peakMargin', 'free'].includes(key))
                .concat([['returnPct', 'Return · %']]) : forward
                ? balances.concat([
                    ['returnPct', 'Adjusted return · %'],
                    ['adjustedDD', 'Adjusted DD · %'],
                    ['adjustedMaxDD', 'Adjusted max DD · %'],
                  ])
                : balances
            }
            headers={['Measure', 'Original', 'Strategy Health', 'Δ Health − original']}
            cells={([key, label]) => [label, fmt(original[key]), fmt(shadow[key]), fmt(delta[key])]}
          />
          <Metrics
            items={[
              ['Avoided losses', fmt(data.avoided), 'skipped · USDT'],
              ['Missed gains', fmt(data.sacrificed), 'skipped · USDT'],
              ['Extra entries', fmt(data.extra), 'Health only'],
            ]}
          />
          {forward && !fixed && (
            <Note>
              Attribution · USDT · additional {fmt(data.additional)} · sizing {fmt(data.sizing)} · open{' '}
              {fmt(data.floating)} · unexplained {fmt(data.residual)}
            </Note>
          )}
          <Note>
            {first
              ? `First difference · ${stamp(first.at)} UTC · ${first.strategy} · ${first.original ?? 'accepted'} / ${first.shadow ?? 'accepted'}`
              : 'No admission difference in the covered sample.'}
          </Note>
        </>
      )}
    </details>
  )
}
export const modeName = (mode: string) =>
  mode === 'observe'
    ? 'Observe'
    : mode === 'paper'
      ? 'Paper Enforce'
      : mode === 'live'
        ? 'Live Enforce'
        : 'N/A'
const describe = (m: Member) => Array.from(new Set([...m.causes, ...m.reasons, ...m.data])).join(' · ')
export const isStale = (health: HealthReport, at: number) =>
  !health.risk.reconciled ||
  at < health.risk.reconciled ||
  at - health.risk.reconciled > health.risk.policy.maxAgeMs
const permission = (m: Member) =>
  m.inactive ? 'Archived' : m.blocked ? 'Blocked' : m.proposed ? 'Suggested hold' : 'No veto'
export function Health({
  health,
  source,
  ranks,
  initial,
  inspect,
  stale,
}: {
  health?: HealthReport
  source: Source
  ranks: Rank[]
  initial: string
  inspect: (key: string) => void
  stale: boolean
}) {
  const [q, search] = useState(initial)
  const [status, setStatus] = useState('')
  const [focus, choose] = useState(initial)
  const [window, change] = useState<'full' | 'period' | 'recent'>('full')
  if (!health)
    return (
      <>
        <Note>
          Health checkpoint unavailable · executor status unknown. Waiting for a reconciled worker report.
        </Note>
        <Table
          items={ranks}
          headers={['Contract', 'Strategy', 'Campaign', 'Health']}
          cells={(r) => [r.symbol, r.name, r.campaign, 'Awaiting data']}
        />
      </>
    )
  const { items, risk, signals, events } = health
  const outdated = stale || isStale(health, source.replay ? source.at : Math.max(Date.now(), source.at))
  const rows = items.filter(
    (m) =>
      (!status || (status === 'Archived' ? m.inactive : !m.inactive && m.state === status)) &&
      [source.label, m.symbol, m.strategy, m.ref.version, risk.campaign, describe(m)]
        .join(' ')
        .toLowerCase()
        .includes(q.trim().toLowerCase()),
  )
  const selected = rows.find((m) => m.strategy === focus)
  const metric = selected?.[window]
  const states = ['Warming up', 'Healthy', 'Watchlist', 'Suspended', 'Revalidating', 'Retired']
  const active = items.filter((m) => !m.inactive)
  const record =
    selected &&
    ranks.find(
      (r) => r.campaign === risk.campaign && r.id === selected.strategy && r.symbol === selected.symbol,
    )
  const history = selected
    ? events.filter((e) => e.state && e.strategy === selected.strategy && e.identity === selected.id)
    : []
  const receipts = selected ? signals.filter((e) => e.identity === selected.id) : []
  const observed = receipts.flatMap((e) => (e.observedNet == null ? [] : [e.observedNet]))
  const avoided = observed.reduce((acc, n) => acc + Math.max(0, -n), 0)
  const missed = observed.reduce((acc, n) => acc + Math.max(0, n), 0)
  return (
    <>
      <Head note={stamp(risk.reconciled) + ' UTC · ' + fmt(risk.elapsedMs, ' ms')}>
        {modeName(risk.mode)} · v{risk.version} · {risk.campaign}
      </Head>
      {health.research && (
        <Head note={stamp(health.research.received) + ' UTC'}>
          Research · {health.research.requestId} · {active.length} active members
        </Head>
      )}
      {outdated && <Note>STALE · last report only. Current admission unknown.</Note>}
      {health.observation && (
        <Note>
          Isolated Observe · since {stamp(health.observation.started)} UTC · sampled{' '}
          {stamp(health.observation.sampled)} UTC · {health.observation.captured} receipts ·{' '}
          {health.observation.gaps} gaps · {health.observation.unknown} unresolved · no veto
        </Note>
      )}
      {health.population && <Members rows={health.population} />}
      {health.portfolio && (
        <ShadowPortfolio
          key={source.label + risk.campaign}
          data={health.portfolio}
          prospective={health.prospective}
          fixed={health.fixed}
        />
      )}
      {!!risk.reasons.length && (
        <Note>
          {risk.mode === 'observe' ? 'Suggested portfolio hold' : 'Portfolio veto'} ·{' '}
          {risk.reasons.join(' · ')}
        </Note>
      )}
      <div className="sys-tools">
        <input
          aria-label="Search health"
          placeholder="Contract, strategy, campaign, reason…"
          value={q}
          onChange={(e) => search(e.target.value)}
        />
        <select aria-label="Health state" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All states · {items.length}</option>
          {items.length > active.length && <option value="Archived">Archived · {items.length - active.length}</option>}
          {states.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        <button
          onClick={() => {
            search('')
            setStatus('')
            choose('')
          }}
        >
          Clear
        </button>
        <button
          onClick={() => {
            const blob = URL.createObjectURL(
              new Blob([JSON.stringify({ schema: 'health.v1', authorization: 'none', ...health })], {
                type: 'application/json',
              }),
            )
            const a = document.createElement('a')
            a.href = blob
            a.download = 'health-' + risk.at + '.json'
            a.click()
            setTimeout(() => URL.revokeObjectURL(blob), 1000)
          }}
        >
          Export evidence
        </button>
      </div>
      <div className="sys-tools">
        {states.map((s) => (
          <button
            key={s}
            className="sys-health"
            data-state={s}
            aria-pressed={s === status}
            onClick={() => setStatus(status === s ? '' : s)}
          >
            {s} {active.filter((m) => m.state === s).length}
          </button>
        ))}
      </div>
      <Table
        key={q + status}
        items={rows}
        select={(m) => choose(m.strategy)}
        selected={(m) => m === selected}
        limit={12}
        headers={[
          'Contract',
          'Strategy',
          'Health',
          'Admission',
          'Closed',
          'Net USDT',
          'PF',
          'OOS PF',
          'DD / cap USDT',
          'Since UTC',
        ]}
        cells={(m) => [
          m.symbol,
          <span title={m.strategy}>{m.strategy.replace(m.ref.source + ':', '')}</span>,
          <span className="sys-health" data-state={m.state}>
            {m.state}
          </span>,
          outdated ? 'Stale' : permission(m),
          m.full.count,
          money(m.full.net),
          fmt(m.full.pf),
          fmt(m.ref.pf),
          fmt(m.full.dd) + ' / ' + fmt(risk.policy.drawdown),
          stamp(m.since).slice(5, 16),
        ]}
      />
      {!selected && (
        <Note>
          USDT · campaign ledger · Factory PF is historical at source. Select a row for evidence. Trading
          authorization is separate.
        </Note>
      )}
      {selected && metric && (
        <>
          <Head note={selected.ref.version + ' · ' + selected.id.slice(0, 12)}>{selected.strategy}</Head>
          <Note>
            {describe(selected) || 'No triggered rules'} ·{' '}
            {selected.returnReady
              ? 'Eligible for manual review'
              : selected.proposed
                ? 'Review suspension and shadow evidence'
                : 'Continue observation'}
          </Note>
          <div className="sys-tools">
            <select
              aria-label="Health sample"
              value={window}
              onChange={(e) => change(e.target.value as typeof window)}
            >
              <option value="full">Full campaign</option>
              <option value="period">Last {risk.policy.days} days</option>
              <option value="recent">Last {risk.policy.window} closed</option>
            </select>
            {record && <button onClick={() => inspect(record.key)}>VIEW CHART</button>}
          </div>
          <Metrics
            items={[
              ['Closed net', fmt(metric.net), 'USDT · ' + metric.known + '/' + metric.count],
              ['Open now', fmt(selected.open), 'USDT · marked'],
              ['Expectancy', fmt(metric.expectancy), 'USDT per close'],
              ['Win rate', fmt(metric.win, '%'), 'all closed'],
              ['PF', fmt(metric.pf), 'gains / losses'],
              ['DD / max', fmt(metric.dd) + ' / ' + fmt(metric.maxDD), 'USDT · peak ' + fmt(metric.peak)],
              ['Loss streak', fmt(metric.streak), 'consecutive'],
              ['Fees / funding', fmt(metric.fees) + ' / ' + fmt(metric.funding), 'USDT'],
            ]}
          />
          <Head note={'Model ' + selected.ref.model.slice(0, 12)}>
            Factory · {selected.ref.source} · {fmt(selected.ref.trades)} closed ·{' '}
            {selected.ref.start ?? 'N/A'} → {selected.ref.end ?? 'N/A'}
          </Head>
          <div>
            WhatIf · campaign net excluding best close {fmt(selected.withoutBest)} USDT · last close{' '}
            {stamp(selected.lastClose)} UTC
          </div>
          <div>
            {fmt(selected.signalCount)} recorded signals · last {stamp(selected.lastSignal)} UTC ·{' '}
            {fmt(selected.period.count / risk.policy.days)} closes/day over {risk.policy.days} days
          </div>
          <Head note="Latest 500 portfolio events">Transitions</Head>
          <Table
            items={history}
            headers={['UTC', 'From', 'To', 'Policy', 'Reasons']}
            cells={(e) => [
              stamp(e.time),
              e.previous ?? 'Start',
              e.state,
              'v' + e.version,
              e.reasons?.join(' · ') || e.event,
            ]}
          />
          {observed.length > 0 && (
            <Note>
              Observe · {observed.length} matched closes in selected period · losses avoided {fmt(avoided)}{' '}
              USDT · profits missed {fmt(missed)} USDT · fixed fills only, latest 500 portfolio decisions.
            </Note>
          )}
          <Head note="Hypothetical · no orders">Signal decisions & shadow</Head>
          <Table
            items={receipts}
            headers={[
              'Bar UTC',
              'Side',
              'Delay ms',
              'Policy',
              'Decision',
              'Spread bps',
              'Entry Δ bps',
              'To first fill ms',
              'Executor',
              'Actual net',
              'Simulation',
              'Before funding USDT',
            ]}
            cells={(e) => [
              stamp(e.bar),
              e.side,
              e.delay,
              'v' + e.version,
              e.applied ? 'Blocked' : e.proposed ? 'Would block' : 'No veto',
              fmt(e.spreadBps),
              fmt(e.entryGapBps),
              fmt(e.fillDelay),
              e.decision ?? 'N/A',
              money(e.observedNet ?? null),
              e.market ?? 'N/A',
              fmt(e.netBeforeFunding),
            ]}
          />
        </>
      )}
    </>
  )
}
