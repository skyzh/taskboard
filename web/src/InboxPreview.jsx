import React, { createContext, useRef, useState } from 'react'
import { BackLink } from './BoardNavigation.jsx'

export const InboxPreviewEnabled = createContext(false)

function describe(row) {
  const kind = row.type === 'question' ? 'Ask' : row.kind === 'watched' ? 'Activity' : 'FYI'
  const title = row.item.task_title || row.item.title || row.item.label || row.item.task_key
  const priority = row.effective_priority || 'normal'
  return { kind, title, priority }
}

export function InboxPreview({ rows, open, disabled, returnHref }) {
  const [peek, setPeek] = useState(null)
  const touch = useRef(false)
  const tapped = useRef(null)
  const active = rows.find(row => row === peek)
  if (!rows.length) return <BackLink className="decision-return" href={returnHref}>End of this pass · Return to Inbox</BackLink>
  const { kind, title, priority } = describe(active || rows[0])
  function clear() {
    setPeek(null)
    tapped.current = null
  }
  return <div className="inbox-preview" onKeyDown={event => { if (event.key === 'Escape') clear() }}>
    <div className="inbox-segments" role="group" aria-label="Upcoming Inbox items">
      {rows.map((row, index) => {
        const item = describe(row)
        return <button type="button" key={row.kind + row.id} disabled={disabled}
          data-priority={item.priority} aria-pressed={row === active}
          aria-label={`${index + 1}. ${item.kind}, ${item.title}, ${item.priority} priority`}
          onPointerEnter={event => { if (event.pointerType === 'mouse') setPeek(row) }}
          onPointerLeave={event => { if (event.pointerType === 'mouse') clear() }}
          onPointerDown={event => { touch.current = event.pointerType === 'touch' }}
          onFocus={() => setPeek(row)} onBlur={clear}
          onClick={event => {
            if (touch.current && event.detail && tapped.current !== row) {
              tapped.current = row
              setPeek(row)
              return
            }
            clear()
            open(index)
          }} />
      })}
    </div>
    {active && <div className="inbox-peek" role="status">
      <strong>{kind} · {priority} priority</strong> {title}
      <div>{active.item.reason || active.item.question || active.item.note}</div>
    </div>}
    <button type="button" disabled={disabled} className="inbox-up-next" onClick={() => open(0)}>
      <strong>Up next · {describe(rows[0]).kind}</strong>
      <span>{describe(rows[0]).title}</span>
      <small>{describe(rows[0]).priority} priority →</small>
    </button>
  </div>
}
