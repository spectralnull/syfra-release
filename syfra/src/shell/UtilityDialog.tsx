import { useEffect, useId, useRef, type ReactNode } from 'react'
import { FiX } from 'react-icons/fi'

interface Props {
  className: string
  title: string
  icon: ReactNode
  onClose: () => void
  children: ReactNode
}

export function UtilityDialog({ className, title, icon, onClose, children }: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  useEffect(() => {
    const dialog = ref.current!
    const previous = document.activeElement
    dialog.showModal()
    return () => {
      dialog.close()
      if (previous instanceof HTMLElement && previous.isConnected)
        previous.focus({ preventScroll: true })
    }
  }, [])

  return (
    <dialog
      ref={ref}
      className={'launcher ' + className}
      aria-labelledby={titleId}
      aria-modal="true"
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || event.defaultPrevented || event.nativeEvent.isComposing) return
        event.preventDefault()
        event.stopPropagation()
        onClose()
      }}
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onClick={(event) => {
        if (event.target !== event.currentTarget) return
        const rect = event.currentTarget.getBoundingClientRect()
        if (
          event.clientX < rect.left ||
          event.clientX > rect.right ||
          event.clientY < rect.top ||
          event.clientY > rect.bottom
        )
          onClose()
      }}
    >
      <div className="launcher-head">
        <span>
          {icon}
          <strong id={titleId}>{title}</strong>
        </span>
        <button
          type="button"
          className="icon-button"
          aria-label={'Close ' + title.toLowerCase()}
          onClick={onClose}
        >
          <FiX />
        </button>
      </div>
      {children}
    </dialog>
  )
}
