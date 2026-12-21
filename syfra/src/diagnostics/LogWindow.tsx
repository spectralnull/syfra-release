import { useMemo, useState } from 'react'
import { FiFileText, FiSearch } from 'react-icons/fi'
import { UtilityDialog } from '../shell/UtilityDialog'
import { useClientDiagnostics } from './client'
import type { DiagnosticEntry } from './types'
import { useRuntimeDiagnostics } from './useRuntimeDiagnostics'
import './logs.css'

const pageSize = 60
const date = new Intl.DateTimeFormat('en-GB', {
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  timeZone: 'UTC',
})

function LogRow({ entry }: { entry: DiagnosticEntry }) {
  const context = [
    ['Symbol', entry.symbol],
    ['Strategy', entry.strategy],
    ['Account', entry.account],
    ['Campaign', entry.campaign],
    ['Code', entry.code],
  ].filter(([, value]) => value)
  const at = new Date(entry.timestamp)
  return (
    <li className="log-row">
      <time dateTime={entry.timestamp} title={at.toISOString()}>
        {at.toISOString().slice(11, 19)}
        <small>{date.format(at)}</small>
      </time>
      <div className="log-event">
        <div className="log-origin">
          <span className="log-level" data-level={entry.level}>
            {entry.level}
          </span>
          <strong>{entry.source}</strong>
          {entry.count && entry.count > 1 ? <span title="Occurrences">×{entry.count}</span> : null}
        </div>
        <p>{entry.message}</p>
        {context.length > 0 && (
          <dl>
            {context.map(([name, value]) => (
              <div key={name}>
                <dt>{name}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        )}
      </div>
    </li>
  )
}

export function LogWindow({ onClose }: { onClose: () => void }) {
  const browser = useClientDiagnostics()
  const [level, setLevel] = useState('all')
  const [source, setSource] = useState('')
  const [query, setQuery] = useState('')
  const [limit, setLimit] = useState(pageSize)
  const history = useRuntimeDiagnostics(level, source, query)
  const { journal, status, browsingHistory } = history
  const entries = useMemo(
    () =>
      browsingHistory
        ? (journal?.entries ?? [])
        : [...(journal?.entries ?? []), ...browser].sort(
            (a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp) || b.id.localeCompare(a.id),
          ),
    [journal, browser, browsingHistory],
  )
  const sources = [...new Set([...history.sources, ...browser.map((entry) => entry.source)])].sort()
  if (source && !sources.includes(source)) sources.push(source)
  const term = query.trim().toLowerCase()
  const matches = browsingHistory
    ? entries
    : entries.filter(
        (entry) =>
          (level === 'all' || entry.level === level) &&
          (!source || entry.source === source) &&
          (!term ||
            [
              entry.timestamp,
              entry.source,
              entry.level,
              entry.message,
              entry.code,
              entry.symbol,
              entry.strategy,
              entry.account,
              entry.campaign,
            ].some((field) => field?.toLowerCase().includes(term))),
      )
  const filtered = level !== 'all' || Boolean(source || term)
  const unavailableSources = journal?.unavailableSources ?? []

  function resetFiltersPage() {
    setLimit(pageSize)
    history.resetPage()
  }

  return (
    <UtilityDialog
      title="Logs"
      className="logs-window"
      icon={<FiFileText size={16} />}
      onClose={onClose}
    >
      <div className="log-filters">
        <label className="log-search">
          <FiSearch aria-hidden="true" />
          <input
            type="search"
            aria-label="Search logs"
            placeholder="Search logs…"
            maxLength={256}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value)
              resetFiltersPage()
            }}
          />
        </label>
        <select
          aria-label="Severity"
          value={level}
          onChange={(event) => {
            setLevel(event.target.value)
            resetFiltersPage()
          }}
        >
          <option value="all">All levels</option>
          <option value="error">Errors</option>
          <option value="warning">Warnings</option>
          <option value="info">Information</option>
        </select>
        <select
          aria-label="Source"
          value={source}
          onChange={(event) => {
            setSource(event.target.value)
            resetFiltersPage()
          }}
        >
          <option value="">All sources</option>
          {sources.map((name) => (
            <option key={name}>{name}</option>
          ))}
        </select>
      </div>
      <div
        key={history.path}
        className="log-scroll"
        role="region"
        aria-label="Log entries"
        tabIndex={0}
      >
        {status === 'unavailable' && (
          <div className="log-service-status" role="status">
            <span>Runtime log unavailable.{journal && ' Showing the last response.'}</span>
            <button type="button" onClick={history.retry}>
              Retry
            </button>
          </div>
        )}
        {unavailableSources.length > 0 && (
          <p className="log-service-status">
            Unavailable sources · {unavailableSources.join(', ')}
          </p>
        )}
        {matches.length > 0 ? (
          <>
            <ol className="log-list">
              {matches.slice(0, limit).map((entry) => (
                <LogRow key={entry.id} entry={entry} />
              ))}
            </ol>
            {matches.length > limit && (
              <button
                type="button"
                className="log-more"
                onClick={() => setLimit((n) => n + pageSize)}
              >
                Show older entries
              </button>
            )}
          </>
        ) : (
          <p className="log-empty" role="status">
            {status === 'loading'
              ? 'Reading logs…'
              : filtered
                ? 'No entries match these filters.'
                : status === 'unavailable'
                  ? browsingHistory
                    ? 'No archive page available.'
                    : 'No browser events recorded.'
                  : 'No diagnostic entries recorded.'}
          </p>
        )}
      </div>
      <div className="log-foot">
        <span>
          {matches.length} {matches.length === 1 ? 'entry' : 'entries'}
          {filtered && ' matched'}
          {browsingHistory && ' on this page'}
        </span>
        <div className="log-page-actions">
          {browsingHistory && (
            <button
              type="button"
              onClick={() => {
                setLimit(pageSize)
                history.latest()
              }}
            >
              Back to latest
            </button>
          )}
          {history.previousPage && (
            <button
              type="button"
              onClick={() => {
                setLimit(pageSize)
                history.previousPage?.()
              }}
            >
              Previous page
            </button>
          )}
          {journal?.hasOlder && (
            <button
              type="button"
              disabled={status !== 'ready'}
              onClick={() => {
                setLimit(pageSize)
                history.loadHistory()
              }}
            >
              Load older logs
            </button>
          )}
        </div>
        <span>{browsingHistory ? 'Server history' : 'Newest first'} · UTC</span>
      </div>
    </UtilityDialog>
  )
}
