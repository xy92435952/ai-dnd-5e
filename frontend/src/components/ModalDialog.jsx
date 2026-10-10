import { useEffect, useRef } from 'react'
import '../styles/modal-dialog.css'

/** Native modal focus/escape handling; returns focus to the opening control. */
export default function ModalDialog({ children, label, onClose, className = '' }) {
  const ref = useRef(null)
  useEffect(() => {
    const element = ref.current
    if (element.showModal) element.showModal()
    else element.setAttribute('open', '')
    return () => { if (element.open && element.close) element.close() }
  }, [])
  return <dialog ref={ref} aria-label={label} className={`game-modal ${className}`}
    onCancel={event => { event.preventDefault(); onClose() }}
    onClick={event => { if (event.target === event.currentTarget) onClose() }}>
    <div className="game-modal-content">{children}</div>
  </dialog>
}
