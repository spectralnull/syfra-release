import { useEffect, useRef, useState } from 'react'
import { FiArrowDown, FiArrowUp, FiCommand, FiCornerDownLeft, FiSearch, FiX } from 'react-icons/fi'
import { launcherTools, type OpenTarget } from './catalog'

export function Launcher({
  onOpen,
  context,
  onClose,
}: {
  onOpen: (target: OpenTarget) => void
  context: string
  onClose: () => void
}) {
  const [filter, setFilter] = useState('')
  const [selected, setSelected] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  const toolChosen = useRef(false)
  const dialog = useRef<HTMLDivElement>(null)
  const query = filter.trim().toLowerCase().replace(/^open\s+/, '')
  const matches = launcherTools.filter((tool) =>
    [tool.name, tool.description, 'open ' + tool.id]
      .join(' ')
      .toLowerCase()
      .includes(query),
  )
  function targetFor(id: (typeof launcherTools)[number]['id']): OpenTarget {
    return id === 'executions' && query && 'orders'.startsWith(query) ? 'orders' : id
  }
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    input.current?.focus()
    return () => {
      if (!toolChosen.current) previous?.focus()
    }
  }, [])

  function openTool(index: number) {
    const item = matches[index]
    if (item) {
      toolChosen.current = true
      onOpen(targetFor(item.id))
      onClose()
    }
  }

  return (
    <div
      className="launcher-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div
        ref={dialog}
        className="launcher"
        role="dialog"
        aria-modal="true"
        aria-labelledby="launcher-title"
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.stopPropagation()
            onClose()
            return
          }
          if (event.key === 'Tab') {
            const items = [
              ...(dialog.current?.querySelectorAll<HTMLElement>('button, input') ?? []),
            ]
            if (event.shiftKey && document.activeElement === items[0]) {
              event.preventDefault()
              items.at(-1)?.focus()
            } else if (!event.shiftKey && document.activeElement === items.at(-1)) {
              event.preventDefault()
              items[0]?.focus()
            }
          }
        }}
      >
        <div className="launcher-head">
          <span>
            <FiCommand size={15} />
            <strong id="launcher-title">Tool launcher</strong>
          </span>
          <button
            className="icon-button"
            title="Close launcher"
            aria-label="Close launcher"
            onClick={onClose}
          >
            <FiX />
          </button>
        </div>
        <div className="launcher-search">
          <FiSearch size={17} />
          <input
            ref={input}
            aria-label="Search tools"
            placeholder="Search tools…"
            value={filter}
            onChange={(event) => {
              setFilter(event.target.value)
              setSelected(0)
            }}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                openTool(selected)
              }
              if (['ArrowUp', 'ArrowDown'].includes(event.key) && matches.length) {
                event.preventDefault()
                const direction = event.key === 'ArrowDown' ? 1 : -1
                const next = (selected + direction + matches.length) % matches.length
                setSelected(next)
                dialog.current?.querySelectorAll('.launcher-results button')[next]?.scrollIntoView({
                  block: 'nearest',
                })
              }
            }}
          />
          <kbd>ESC</kbd>
        </div>
        <div className="launcher-results">
          {matches.map(({ id, name, Icon, description }, index) => (
            <button
              key={id}
              className={index === selected ? 'chosen' : ''}
              onFocus={() => setSelected(index)}
              onPointerMove={() => setSelected(index)}
              onClick={() => openTool(index)}
            >
              <span className="result-icon">
                <Icon size={18} />
              </span>
              <span className="result-label">
                <strong>{name}</strong>
                <small>{description}</small>
              </span>
              <code>open {targetFor(id)}</code>
            </button>
          ))}
          {!matches.length && <p className="launcher-empty">No matching tools.</p>}
        </div>
        <div className="launcher-foot">
          <span>
            <FiArrowUp />
            <FiArrowDown /> navigate
          </span>
          <span>
            <FiCornerDownLeft /> open tool
          </span>
          <span className="launcher-context">{context}</span>
        </div>
      </div>
    </div>
  )
}
