import React, { useCallback, useEffect, useId, useRef } from 'react'

export function useDropdownPosition() {
  const popupId = useId()
  const trigger = useRef(null)
  const popup = useRef(null)
  const positionPopup = useCallback(() => {
    const panel = popup.current
    const anchor = trigger.current.getBoundingClientRect()
    const viewport = window.visualViewport
    const { clientHeight, clientWidth } = document.documentElement
    const top = viewport?.offsetTop ?? 0
    const left = viewport?.offsetLeft ?? 0
    const right = left + (viewport?.width ?? clientWidth)
    const bottom = top + (viewport?.height ?? clientHeight)
    const edge = 8
    const gap = 4
    const width = Math.min(Math.max(anchor.width, 216), right - left - edge * 2)
    const above = anchor.top - top - edge - gap
    const below = bottom - anchor.bottom - edge - gap
    const openAbove = below < 384 && above > below
    const start = getComputedStyle(trigger.current).direction === 'rtl' ? anchor.right - width : anchor.left
    Object.assign(panel.style, {
      left: `${Math.max(left + edge, Math.min(start, right - width - edge))}px`,
      top: openAbove ? 'auto' : `${anchor.bottom + gap}px`,
      bottom: openAbove ? `${clientHeight - anchor.top + gap}px` : 'auto',
      width: `${width}px`,
    })
    panel.style.setProperty('--available-height', `${Math.max(0, openAbove ? above : below)}px`)
  }, [])
  useEffect(() => {
    function reposition() {
      if (popup.current?.matches(':popover-open')) positionPopup()
    }
    const viewport = window.visualViewport
    window.addEventListener('scroll', reposition, { passive: true })
    window.addEventListener('resize', reposition)
    viewport?.addEventListener('scroll', reposition, { passive: true })
    viewport?.addEventListener('resize', reposition)
    return () => {
      window.removeEventListener('scroll', reposition)
      window.removeEventListener('resize', reposition)
      viewport?.removeEventListener('scroll', reposition)
      viewport?.removeEventListener('resize', reposition)
    }
  }, [positionPopup])
  return { popupId, trigger, popup, positionPopup }
}

export default function Dropdown({ label, summary, children }) {
  const { popupId, trigger, popup, positionPopup } = useDropdownPosition()

  function navigate(event) {
    const keys = ['ArrowDown', 'ArrowUp', 'Home', 'End']
    if (!keys.includes(event.key)) return
    event.preventDefault()
    const panel = popup.current
    if (!panel.matches(':popover-open')) panel.showPopover()
    const choices = [...panel.querySelectorAll('button:enabled, input:enabled')]
    const index = choices.indexOf(event.target)
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? choices.length - 1
      : event.key === 'ArrowDown' ? (index + 1) % choices.length : index <= 0 ? choices.length - 1 : index - 1
    choices[next]?.focus()
  }

  return <>
    <button type="button" ref={trigger} popoverTarget={popupId} className="queue-status-trigger"
      onClick={() => trigger.current.focus({ preventScroll: true })} onKeyDown={navigate}>
      {label} · {summary}
    </button>
    <fieldset ref={popup} id={popupId} popover="auto" className="queue-status-popup"
      onBeforeToggle={event => { if (event.newState === 'open') positionPopup() }}
      onKeyDown={navigate}>
      <legend className="visually-hidden">{label}</legend>
      {children}
    </fieldset>
  </>
}
