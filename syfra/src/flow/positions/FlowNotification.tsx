import { FiX } from 'react-icons/fi'
import type { FlowNotice } from './observation'
import './notification.css'

export function FlowNotification({
  notice,
  count,
  onInspect,
  onDismiss,
}: {
  notice: FlowNotice
  count: number
  onInspect: () => void
  onDismiss: () => void
}) {
  const label = [
    '[FLOW]',
    notice.symbol,
    notice.side.toUpperCase(),
    notice.strategy,
    notice.event.kind === 'open' ? 'Position opened' : 'Position closed',
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <div className="flow-notification" role="status" aria-live="polite">
      <button type="button" onClick={onInspect} title={label}>
        {label}
      </button>
      {count > 1 && <small aria-label={count + ' pending notifications'}>+{count - 1}</small>}
      <button type="button" aria-label="Dismiss execution notification" onClick={onDismiss}>
        <FiX />
      </button>
    </div>
  )
}
