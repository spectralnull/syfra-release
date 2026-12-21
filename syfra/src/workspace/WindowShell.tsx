import type { ReactNode } from 'react'
import { FiCopy, FiCrosshair, FiGrid, FiMaximize, FiMinimize, FiX } from 'react-icons/fi'
import type { WindowLayout } from './useWindowLayout'
import type { WindowFramePlacement } from './WindowSurface'

type Props<Id extends string> = WindowFramePlacement & {
  id: Id
  workspace: WindowLayout<Id>
  title: string
  caption?: string
  icon: ReactNode
  children: ReactNode
}

export function WindowShell<Id extends string>({
  id,
  workspace: ws,
  title,
  caption,
  icon,
  children,
  style,
  dragState,
  onDrag,
  onResize,
}: Props<Id>) {
  const { state } = ws
  const panel = state.windows[id]
  const focused = state.focus === id
  return (
    <section
      className={
        'sy-window' +
        (state.active === id ? ' sy-active' : '') +
        (panel.floating && !focused ? ' sy-floating' : '')
      }
      data-tool={id}
      data-drag={dragState}
      data-active={state.active === id}
      data-floating={panel.floating}
      aria-label={title + ' window'}
      style={style}
      hidden={!!state.focus && !focused}
      tabIndex={-1}
      onPointerDownCapture={() => ws.activate(id)}
      onFocusCapture={() => ws.activate(id)}
    >
      <header
        className="sy-window-chrome"
        onPointerDown={(e) => {
          if (e.button !== 0 || (e.target as Element).closest('button')) return
          e.currentTarget.closest<HTMLElement>('[data-tool]')?.focus({ preventScroll: true })
          if (!focused) onDrag(e)
        }}
        onDoubleClick={(e) => {
          if (!(e.target as Element).closest('button')) ws.toggleFocus(id)
        }}
      >
        <span className={'sy-tool-icon sy-icon-' + id}>{icon}</span>
        <h2>{title}</h2>
        {caption && (
          <span className="sy-window-symbol" title={caption}>
            :: {caption}
          </span>
        )}
        <span className="sy-window-spacer" />
        <span className="sy-tool-actions">
          <button
            type="button"
            title={(panel.floating ? 'Dock ' : 'Float ') + title}
            aria-label={(panel.floating ? 'Dock ' : 'Float ') + title}
            onClick={() => ws.toggleFloating(id)}
          >
            {panel.floating ? <FiGrid /> : <FiCopy />}
          </button>
          <button
            type="button"
            title={(focused ? 'Restore ' : 'Focus ') + title}
            aria-label={(focused ? 'Restore ' : 'Focus ') + title}
            aria-pressed={focused}
            onClick={() => ws.toggleFocus(id)}
          >
            {focused ? <FiMinimize /> : <FiMaximize />}
          </button>
          <button
            type="button"
            title={'Close ' + title}
            aria-label={'Close ' + title}
            onClick={() => ws.close(id)}
          >
            <FiX />
          </button>
        </span>
      </header>
      <div className="sy-tool-body">{children}</div>
      {panel.floating && !focused && (
        <div
          className="sy-resize-handle"
          role="presentation"
          title={'Drag to resize ' + title}
          data-resize={id}
          onPointerDown={onResize}
        >
          <svg width="11" height="11" viewBox="0 0 11 11" aria-hidden="true">
            <path d="M1 10L10 1M5 10L10 5" fill="none" stroke="currentColor" />
          </svg>
        </div>
      )}
      {dragState === 'target' && (
        <div className="sy-drop-indicator">
          <FiCrosshair /> Swap tiles
        </div>
      )}
    </section>
  )
}
