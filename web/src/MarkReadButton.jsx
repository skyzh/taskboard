import React from 'react'
import { MailCheck } from 'lucide-react'

export default function MarkReadButton({ busy, disabled, onClick, showLabel = false,
  className = 'mark-read-button', label = 'Mark read' }) {
  return <button className={className} type="button" aria-label={label} title={label}
    aria-disabled={disabled || undefined} aria-busy={busy || undefined}
    data-acknowledgment-mark-read={showLabel || undefined} onClick={disabled ? undefined : onClick}>
    <MailCheck size={19} aria-hidden="true" />
    {showLabel && <span>{label}</span>}
  </button>
}
