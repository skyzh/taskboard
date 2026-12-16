import React, { createContext, useLayoutEffect, useRef, useState } from 'react'
import { BackLink } from './BoardNavigation.jsx'

export const InboxPreviewEnabled = createContext(false)

function describe(row) {
  const kind = row.type === 'question' ? 'Ask' : row.kind === 'watched' ? 'Activity' : 'FYI'
  const title = row.item.task_title || row.item.title || row.item.label || row.item.task_key
  const priority = row.effective_priority || 'normal'
  return { kind, title, priority }
}

export function InboxPreview({ rows, current, next, open, disabled, returnHref }) {
  const [peek, setPeek] = useState(null)
  const touch = useRef(false)
  const tapped = useRef(null)
  const active = rows.find(row => row === peek)
  const marker = useRef(null)
  const position = rows.findIndex(row => row.kind === current?.kind && String(row.id) === String(current.id))
  useLayoutEffect(() => {
    const button = marker.current
    if (!button) return
    const strip = button.parentElement
    strip.scrollLeft = button.offsetLeft - (strip.clientWidth - button.offsetWidth) / 2
  }, [position, rows.length])
  function clear() {
    setPeek(null)
    tapped.current = null
  }
  return <div className="inbox-preview" onKeyDown={event => { if (event.key === 'Escape') clear() }}>
    {rows.length > 0 && <div className="inbox-segments" role="group" aria-label="Open Inbox items">
      {rows.map((row, index) => {
        const item = describe(row)
        return <button type="button" key={row.kind + row.id} disabled={disabled}
          ref={index === position ? marker : null} aria-current={index === position ? 'step' : undefined}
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
            if (index !== position) open(row)
          }} />
      })}
    </div>}
    {active && <div className="inbox-peek" role="status">
      <strong>{describe(active).kind} · {describe(active).priority} priority</strong> {describe(active).title}
      <div>{active.item.reason || active.item.question || active.item.note}</div>
    </div>}
    {next ? <button type="button" disabled={disabled} className="inbox-up-next" onClick={() => open()}>
      <strong>Up next · {describe(next).kind}</strong>
      <span>{describe(next).title}</span>
      <small>{describe(next).priority} priority →</small>
    </button> : <BackLink className="decision-return" href={returnHref}>End of this pass · Return to Inbox</BackLink>}
  </div>
}
