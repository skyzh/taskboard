import React from 'react'
import { MailCheck } from 'lucide-react'

export default function MarkReadButton({ busy, disabled, onClick }) {
  return <button className="mark-read-button" type="button" aria-label="Mark read" title="Mark read"
    aria-busy={busy || undefined} disabled={disabled} onClick={onClick}>
    <MailCheck size={19} aria-hidden="true" />
  </button>
}
