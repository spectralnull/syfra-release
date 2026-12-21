import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { FiChevronUp, FiCommand, FiCornerDownLeft } from 'react-icons/fi'
import type { ResearchSession } from '../research/useResearch'
import { researchText } from '../research/session'
import { ResearchEditor } from '../research/ResearchEditor'
import { commands, runCommand, type ShellActions } from './commands'
import { desktopIds, type DesktopId } from '../workspace/desktops'

const historyKey = 'syfra.command-history.v1'
const modeTitles: Record<string, string> = {
  tile: 'TILED',
  float: 'FLOAT',
  focus: 'FOCUS',
  hybrid: 'HYBRID',
}
function readHistory(): string[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(historyKey) ?? '[]')
    return Array.isArray(saved)
      ? saved.filter((v): v is string => typeof v === 'string').slice(0, 40)
      : []
  } catch {
    return []
  }
}

type Props = {
  notification?: React.ReactNode
  research: ResearchSession
  onResearch: () => void
  onSettings: (section?: 'research') => void
  onLocal?: () => void
  actions: ShellActions
  desktop: DesktopId
  inputRef: React.RefObject<HTMLInputElement>
  onOpen: () => void
}
export function CommandBar({
  notification,
  research,
  onResearch,
  onSettings,
  onLocal,
  actions,
  desktop,
  inputRef,
  onOpen,
}: Props) {
  const mode = actions.layout?.mode
  const [value, setValue] = useState('')
  const [focused, setFocused] = useState(false)
  const [searching, setSearching] = useState(false)
  const [selected, setSelected] = useState(0)
  const [feedback, setFeedback] = useState('')
  const [dismissed, setDismissed] = useState(false)
  const [history, setHistory] = useState(readHistory)
  const historyIndex = useRef(-1)
  const restoreButton = useRef<HTMLButtonElement>(null)
  const focusRestoreButton = useRef(false)
  const showingResearch = desktop === 'research' && research.visible
  const { minimize } = research
  useEffect(() => {
    if (desktop !== 'research' && research.visible) minimize()
  }, [desktop, research.visible, minimize])
  useLayoutEffect(() => {
    if (!showingResearch && focusRestoreButton.current) {
      focusRestoreButton.current = false
      restoreButton.current?.focus({ preventScroll: true })
    }
  }, [showingResearch])
  const historyQuery = value.trim().toLowerCase()
  const slashQuery =
    historyQuery.startsWith('/') && historyQuery.length > 1 ? historyQuery.slice(1) : null
  const matches =
    !focused || dismissed
      ? []
      : searching
        ? history.filter((item) => item.toLowerCase().includes(historyQuery)).slice(0, 6)
        : value.trim()
          ? commands(actions.layout)
              .filter(
                (item) =>
                  item.toLowerCase().startsWith(historyQuery) ||
                  (slashQuery !== null && item.toLowerCase().startsWith(slashQuery)),
              )
              .slice(0, 6)
          : []
  const selectedMatch = matches[selected] ?? matches[0]

  useEffect(() => {
    if (!feedback) return
    const timer = window.setTimeout(() => setFeedback(''), 6000)
    return () => window.clearTimeout(timer)
  }, [feedback])

  function showSuggestions(query: string, fromHistory = false) {
    inputRef.current?.focus()
    setSearching(fromHistory)
    setSelected(0)
    setDismissed(false)
    setValue(query)
    setFeedback('')
    historyIndex.current = -1
  }
  function searchHistory() {
    showSuggestions('', true)
  }
  function openResearch(body: string) {
    setFeedback('')
    setSearching(false)
    setDismissed(true)
    setValue('')
    onResearch()
    research.open(body)
  }
  function submit(command: string) {
    const body = researchText(command)
    if (body !== null) {
      openResearch(body)
      return
    }
    if (!command.trim()) {
      inputRef.current?.focus()
      return
    }
    const next = [command, ...history.filter((item) => item !== command)].slice(0, 40)
    setHistory(next)
    try {
      localStorage.setItem(historyKey, JSON.stringify(next))
    } catch {
      /* Keep session history in memory. */
    }
    historyIndex.current = -1
    setSearching(false)
    setValue('')
    setSelected(0)
    setDismissed(false)
    setFeedback(runCommand(command, actions))
  }
  function complete() {
    inputRef.current?.focus()
    if (selectedMatch) {
      setValue(selectedMatch)
      setSearching(false)
      setDismissed(true)
    } else if (!value) {
      showSuggestions('open ')
    }
  }
  function recall(direction: number) {
    inputRef.current?.focus()
    if (!history.length) {
      searchHistory()
      return
    }
    historyIndex.current = Math.min(
      history.length - 1,
      Math.max(-1, historyIndex.current + direction),
    )
    setValue(history[historyIndex.current] ?? '')
    setDismissed(true)
    setSearching(false)
  }
  useEffect(() => {
    function slash(event: KeyboardEvent) {
      if (
        event.defaultPrevented ||
        event.repeat ||
        event.isComposing ||
        event.key !== '/' ||
        event.altKey ||
        event.ctrlKey ||
        event.metaKey ||
        document.querySelector('[aria-modal="true"]') ||
        showingResearch
      )
        return
      const target = event.target
      if (
        target instanceof HTMLElement &&
        (target.isContentEditable || target.closest('input,textarea,select,[role="textbox"]'))
      )
        return
      event.preventDefault()
      setSearching(false)
      setDismissed(false)
      setSelected(0)
      setFeedback('')
      setValue('/')
      inputRef.current?.focus()
    }
    window.addEventListener('keydown', slash)
    return () => window.removeEventListener('keydown', slash)
  }, [showingResearch, inputRef])
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (
        event.defaultPrevented ||
        event.isComposing ||
        event.repeat ||
        event.altKey ||
        !(event.ctrlKey || event.metaKey)
      )
        return
      if (document.querySelector('[aria-modal="true"]')) return
      const target = event.target
      if (
        target instanceof HTMLElement &&
        target !== inputRef.current &&
        (target.isContentEditable || target.closest('input,textarea,select'))
      )
        return
      switch (event.key.toLowerCase()) {
        case 'r':
          event.preventDefault()
          searchHistory()
          break
        case 'o':
          event.preventDefault()
          onOpen()
          break
        case 's':
          event.preventDefault()
          setFeedback(runCommand('save', actions))
          break
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [actions, inputRef, onOpen])
  return (
    <footer className="terminal-bar" aria-label="Command console">
      {showingResearch && (
        <ResearchEditor
          session={research}
          onSettings={onSettings}
          onLocal={onLocal}
          onSubmit={research.submit}
          onMinimize={() => {
            focusRestoreButton.current = true
            minimize()
          }}
          onClose={() => {
            research.close()
            inputRef.current?.focus()
          }}
        />
      )}
      <form
        className="command-form"
        onSubmit={(event) => {
          event.preventDefault()
          submit(selectedMatch ?? value)
        }}
      >
        <label className="command-prompt" htmlFor="command-input">
          &gt;_
        </label>
        <input
          id="command-input"
          ref={inputRef}
          aria-label={searching ? 'Search command history' : 'Workspace command'}
          spellCheck={false}
          autoComplete="off"
          value={value}
          placeholder={searching ? 'Search command history…' : feedback}
          onPaste={(event) => {
            const node = event.currentTarget
            const text = event.clipboardData.getData('text/plain')
            const inserted =
              value.slice(0, node.selectionStart ?? value.length) +
              text +
              value.slice(node.selectionEnd ?? value.length)
            const body = researchText(
              value === '/' && researchText(text) !== null ? text : inserted,
            )
            if (body !== null) {
              event.preventDefault()
              openResearch(body)
            }
          }}
          onChange={(e) => {
            const command = e.target.value
            const body = researchText(command)
            if (body !== null && command.trimStart().length > '/pesquisa'.length) {
              openResearch(body)
              return
            }
            setValue(command)
            setDismissed(false)
            setSelected(0)
            setFeedback('')
            historyIndex.current = -1
          }}
          onFocus={() => setFocused(true)}
          onBlur={() => {
            setFocused(false)
            if (searching) setValue('')
            setSearching(false)
          }}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && researchText(value) !== null) {
              event.preventDefault()
              if (!event.repeat && !event.nativeEvent.isComposing) submit(value)
              return
            }
            if (event.key === 'Escape') {
              setSearching(false)
              setDismissed(true)
              if (searching) setValue('')
              inputRef.current?.blur()
              return
            }
            if (event.key === 'Tab' && matches.length) {
              event.preventDefault()
              complete()
              return
            }
            if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
              event.preventDefault()
              if (matches.length) {
                setSelected(
                  (i) => (i + (event.key === 'ArrowUp' ? -1 : 1) + matches.length) % matches.length,
                )
              } else recall(event.key === 'ArrowUp' ? 1 : -1)
            }
            if (event.key === 'Enter' && searching && !matches.length) {
              event.preventDefault()
            }
          }}
        />
        <span className="sr-only" role="status">
          {feedback}
        </span>
        {(matches.length > 0 || searching) && focused && (
          <div className="command-suggestions">
            <div className="suggest-caption">
              {searching ? 'Command history' : 'Commands'}
              <span>Tab to complete</span>
            </div>
            {matches.map((item, i) => (
              <button
                type="button"
                key={item}
                className={i === selected ? 'chosen' : ''}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => submit(item)}
              >
                {item}
                <FiCornerDownLeft />
              </button>
            ))}
            {!matches.length && (
              <p className="no-commands">
                {history.length ? 'No matching commands.' : 'No commands recorded yet.'}
              </p>
            )}
          </div>
        )}
        <button
          type="button"
          className="launcher-trigger"
          aria-label="Launcher"
          aria-keyshortcuts="Control+k Meta+k"
          aria-haspopup="dialog"
          title="Tool launcher (Ctrl K)"
          onClick={onOpen}
        >
          <FiCommand size={14} aria-hidden="true" />
          <span>Launcher</span>
          <kbd>Ctrl K</kbd>
        </button>
        {notification ?? (
          <div className="terminal-hints">
            {(
              [
                ['Enter', 'run', () => submit(selectedMatch ?? value)],
                ['↑↓', 'history', () => recall(1)],
                ['Tab', 'complete', complete],
                ['Ctrl+r', 'search', searchHistory],
                ['Ctrl+o', 'open', onOpen],
                ...(mode ? [['Ctrl+s', 'save', () => setFeedback(runCommand('save', actions))] as const] : []),
                ['Alt+1–5', 'workspace', () => showSuggestions('workspace ')],
              ] as const
            ).map(([key, label, action]) => (
              <button
                key={key}
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={action}
                title={key + ' · ' + label}
              >
                <kbd>[{key}]</kbd> {label}
              </button>
            ))}
          </div>
        )}
        <div className="terminal-session-controls">
          {research.editor && !showingResearch && (
            <button
              type="button"
              className="research-restore"
              ref={restoreButton}
              aria-label="Restaurar pesquisa"
              aria-haspopup="dialog"
              title="Restaurar pesquisa"
              onClick={() => {
                onResearch()
                research.open()
              }}
            >
              <FiChevronUp aria-hidden="true" /> /pesquisa
            </button>
          )}
          {mode && <strong className="terminal-mode">
            {String(desktopIds.indexOf(desktop) + 1).padStart(2, '0')} / {modeTitles[mode] ?? mode}
          </strong>}
        </div>
      </form>
    </footer>
  )
}
