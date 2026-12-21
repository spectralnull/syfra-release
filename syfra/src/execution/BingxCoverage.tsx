import { useState } from 'react'
import type { BingxCatalog, BingxEnvironment } from './contracts'
import { utcTime } from './presentation'
import './coverage.css'

const pageSize = 6
type Filter = 'all' | 'eligible' | 'excluded'

export function currentCatalog(catalog?: BingxCatalog) {
  return (
    catalog?.status === 'ready' && catalog.expiresAtMs != null && catalog.expiresAtMs > Date.now()
  )
}

export function BingxCoverage({
  catalog,
  environment,
  readError,
  disabled,
  onRefresh,
}: {
  catalog?: BingxCatalog
  environment: BingxEnvironment
  readError?: string
  disabled: boolean
  onRefresh: () => Promise<boolean>
}) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [page, setPage] = useState(0)
  const [refreshing, setRefreshing] = useState(false)
  async function refresh() {
    setRefreshing(true)
    try {
      await onRefresh()
    } finally {
      setRefreshing(false)
    }
  }
  const hasSnapshot = catalog?.updatedAtMs != null
  const ready = currentCatalog(catalog)
  const health =
    hasSnapshot && readError
      ? 'Last known'
      : ready
        ? 'Current'
        : hasSnapshot
          ? 'Expired'
          : 'Unavailable'
  const term = query.trim().toUpperCase()
  const eligible = catalog?.symbols ?? []
  const excluded = catalog?.excluded ?? {}
  const reasons = Object.entries(catalog?.commonExclusions ?? {}).sort(
    ([left, a], [right, b]) => b - a || left.localeCompare(right),
  )
  const candidates =
    filter === 'eligible'
      ? eligible
      : filter === 'excluded'
        ? Object.keys(excluded)
        : [...eligible, ...Object.keys(excluded)]
  const symbols = candidates.filter(
    (symbol) => symbol.includes(term) || catalog?.pairs[symbol]?.includes(term),
  )
  const lastPage = Math.max(0, Math.ceil(symbols.length / pageSize) - 1)
  const currentPage = Math.min(page, lastPage)
  const offset = currentPage * pageSize
  return (
    <section className="exec-section contract-coverage" aria-label="BingX contract coverage">
      <div className="coverage-heading">
        <h3>Contract coverage · {environment === 'vst' ? 'VST' : 'mainnet'}</h3>
        <span data-current={ready && !readError}>{health}</span>
        <button
          type="button"
          className="st-action"
          disabled={disabled || refreshing}
          onClick={() => void refresh()}
        >
          {refreshing ? 'Refreshing…' : 'Refresh listings'}
        </button>
      </div>
      {hasSnapshot ? (
        <>
          <dl className="coverage-counts">
            <div>
              <dt>Eligible pairs</dt>
              <dd>{eligible.length}</dd>
            </div>
            <div>
              <dt>Common bases</dt>
              <dd>{catalog.intersectionCount}</dd>
            </div>
            <div>
              <dt>Bybit bases</dt>
              <dd>{catalog.bybitCount}</dd>
            </div>
            <div>
              <dt>BingX bases</dt>
              <dd>{catalog.bingxCount}</dd>
            </div>
          </dl>
          <p className="coverage-time">Updated {utcTime(catalog.updatedAtMs)}</p>
          <details>
            <summary>Browse contracts</summary>
            {reasons.length > 0 && (
              <details className="coverage-reasons">
                <summary>
                  Excluded common bases · {reasons.reduce((sum, [, count]) => sum + count, 0)}
                </summary>
                <dl className="account-balance">
                  {reasons.map(([reason, count]) => (
                    <div key={reason}>
                      <dt>{reason}</dt>
                      <dd>{count}</dd>
                    </div>
                  ))}
                </dl>
              </details>
            )}
            <div className="coverage-controls">
              <input
                aria-label="Search contract coverage"
                type="search"
                placeholder="Search contract…"
                value={query}
                onChange={(event) => {
                  setQuery(event.target.value)
                  setPage(0)
                }}
              />
              <select
                aria-label="Coverage filter"
                value={filter}
                onChange={(event) => {
                  setFilter(event.target.value as Filter)
                  setPage(0)
                }}
              >
                <option value="all">All signals</option>
                <option value="eligible">Eligible</option>
                <option value="excluded">Excluded</option>
              </select>
            </div>
            <table>
              <thead>
                <tr>
                  <th>Bybit signal</th>
                  <th>BingX contract / exclusion</th>
                </tr>
              </thead>
              <tbody>
                {symbols.slice(offset, offset + pageSize).map((symbol) => (
                  <tr key={symbol}>
                    <td>{symbol}</td>
                    <td className={catalog.pairs[symbol] ? 'mapped-contract' : undefined}>
                      {catalog.pairs[symbol] ?? excluded[symbol]}
                    </td>
                  </tr>
                ))}
                {!symbols.length && (
                  <tr>
                    <td colSpan={2}>No matching contracts.</td>
                  </tr>
                )}
              </tbody>
            </table>
            <div className="coverage-pagination">
              <span>
                {symbols.length
                  ? `${offset + 1}–${Math.min(offset + pageSize, symbols.length)} of ${symbols.length}`
                  : '0 results'}
              </span>
              <button
                type="button"
                className="st-action"
                aria-label="Previous coverage page"
                disabled={currentPage === 0}
                onClick={() => setPage(currentPage - 1)}
              >
                ‹
              </button>
              <button
                type="button"
                className="st-action"
                aria-label="Next coverage page"
                disabled={currentPage === lastPage}
                onClick={() => setPage(currentPage + 1)}
              >
                ›
              </button>
            </div>
          </details>
        </>
      ) : (
        <p className="account-message">
          Refresh listings to load the public catalogs for this environment.
        </p>
      )}
      {catalog?.lastError && (
        <p className="account-message error" role="status">
          {catalog.lastError}
        </p>
      )}
      {hasSnapshot && !ready && (
        <p className="account-message">New BingX entries require a current catalog.</p>
      )}
      {catalog?.nextRefreshMs != null && (
        <p className="coverage-time">Next check {utcTime(catalog.nextRefreshMs)}</p>
      )}
    </section>
  )
}
