import { useRef } from 'react'
import { FiChevronDown, FiChevronLeft, FiChevronRight, FiChevronUp, FiSearch } from 'react-icons/fi'
import { direction } from './display'
import { columns, displayCell, labels, type Sort } from './registry'
import type { FieldPosition } from './types'

const pageSize = 8

export function PositionRegistry({
  tab,
  rows,
  selected,
  onPick,
  query,
  onSearch,
  sort,
  onSort,
  asOf,
  empty,
}: {
  tab: FieldPosition['status']
  rows: FieldPosition[]
  selected: FieldPosition | null
  onPick: (position: FieldPosition) => void
  query: string
  onSearch: (value: string) => void
  sort: Sort
  onSort: (choice: Sort) => void
  asOf: number | null
  empty: string
}) {
  const start = Math.max(
    0,
    Math.floor(rows.findIndex((p) => p.id === selected?.id) / pageSize) * pageSize,
  )
  const visible = rows.slice(start, start + pageSize)
  const body = useRef<HTMLTableSectionElement>(null)
  const titles = columns[tab]
  return (
    <section className="pos-registry" aria-label="Position registry">
      <div className="pos-registry-bar">
        <h3>Position registry</h3>
        <label className="pos-search">
          <FiSearch aria-hidden="true" />
          <input
            type="search"
            aria-label="Filter positions"
            placeholder="Contract / strategy"
            value={query}
            onChange={(e) => onSearch(e.target.value)}
          />
        </label>
        <div className="pos-pagination">
          <span>
            {rows.length
              ? start + 1 + '–' + (start + visible.length) + ' / ' + rows.length
              : '0 / 0'}
          </span>
          <button
            type="button"
            aria-label="Previous positions"
            disabled={start === 0}
            onClick={() => onPick(rows[start - pageSize])}
          >
            <FiChevronLeft />
          </button>
          <button
            type="button"
            aria-label="Next positions"
            disabled={start + visible.length >= rows.length}
            onClick={() => onPick(rows[start + pageSize])}
          >
            <FiChevronRight />
          </button>
        </div>
      </div>
      <div className="pos-table-scroll">
        <table aria-label={tab === 'open' ? 'Open positions' : 'Closed positions'}>
          <thead>
            <tr>
              {titles.map((key) => (
                <th
                  scope="col"
                  key={key}
                  data-key={key}
                  aria-sort={
                    sort.column === key ? (sort.descending ? 'descending' : 'ascending') : 'none'
                  }
                >
                  <button
                    type="button"
                    title={'Sort by ' + labels[key]}
                    onClick={() =>
                      onSort({
                        column: key,
                        descending:
                          sort.column === key
                            ? !sort.descending
                            : !['symbol', 'side', 'strategyId'].includes(key),
                      })
                    }
                  >
                    {labels[key]}
                    {sort.column === key && (sort.descending ? <FiChevronDown /> : <FiChevronUp />)}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody ref={body}>
            {visible.map((row, index) => (
              <tr
                key={row.id}
                data-position-id={row.id}
                data-selected={row.id === selected?.id}
                onClick={() => onPick(row)}
              >
                {titles.map((key) => {
                  const label = displayCell(row, key, asOf)
                  return (
                    <td
                      key={key}
                      data-key={key}
                      title={key === 'origin' && row.sharedExposure ? label + ' · shared exchange exposure' : label}
                      data-direction={
                        key === 'unrealizedPnl' || key === 'netPnl' || key === 'roiPct'
                          ? direction(row[key])
                          : undefined
                      }
                    >
                      {key === 'symbol' ? (
                        <button
                          type="button"
                          aria-label={['Select', row.symbol, row.side, row.origin, row.strategyName ?? row.strategyId, 'position'].filter(Boolean).join(' ')}
                          aria-pressed={row.id === selected?.id}
                          onKeyDown={(e) => {
                            if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
                            e.preventDefault()
                            const next = index + (e.key === 'ArrowDown' ? 1 : -1)
                            if (visible[next]) {
                              onPick(visible[next])
                              body.current?.rows[next]?.querySelector('button')?.focus()
                            }
                          }}
                        >
                          {label}
                        </button>
                      ) : key === 'origin' ? (
                        <span className="pos-origin" data-origin={row.origin}>
                          {label}{row.sharedExposure && <span aria-label="Shared exchange exposure"> · shared</span>}
                        </span>
                      ) : (
                        label
                      )}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!rows.length && (
        <p className="pos-message">{query.trim() ? 'No positions match this search.' : empty}</p>
      )}
    </section>
  )
}
