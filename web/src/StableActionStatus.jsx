import React, { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { Check } from 'lucide-react'
import './stable-action-status.css'

function actionStatusHost() {
  let host = document.getElementById('board-action-statuses')
  if (!host) {
    host = document.createElement('div')
    host.id = 'board-action-statuses'
    host.className = 'board-action-statuses'
    document.body.append(host)
  }
  return host
}

export default function StableActionStatus({ message, receiptKey }) {
  const [host, setHost] = useState(null)
  const [visible, setVisible] = useState(null)
  const [announcement, setAnnouncement] = useState('')

  useEffect(() => setHost(actionStatusHost()), [])

  useEffect(() => {
    setVisible(message)
    setAnnouncement('')
    if (!message) return

    // Clear the live region before announcing again, even for identical receipts.
    const announce = window.setTimeout(() => setAnnouncement(message), 50)
    const dismiss = window.setTimeout(() => setVisible(null), 6000)
    return () => {
      window.clearTimeout(announce)
      window.clearTimeout(dismiss)
    }
  }, [message, receiptKey])

  return host && createPortal(<>
    <span className="visually-hidden" role="status" aria-atomic="true">{announcement}</span>
    {visible && <div className="stable-action-status" aria-hidden="true">
      <Check size={18} aria-hidden="true" />
      <span>{visible}</span>
    </div>}
  </>, host)
}
