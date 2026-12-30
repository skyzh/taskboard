import React, { useCallback, useEffect, useId, useRef } from 'react'
import { dropdownSearch } from './dropdownSearch.js'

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
    const available = Math.max(0, right - left - edge * 2)
    panel.style.minWidth = `${Math.min(Math.max(anchor.width, 216), available)}px`
    panel.style.maxWidth = `${available}px`
    const width = panel.getBoundingClientRect().width
    const above = anchor.top - top - edge - gap
    const below = bottom - anchor.bottom - edge - gap
    const openAbove = below < 384 && above > below
    const start = getComputedStyle(trigger.current).direction === 'rtl' ? anchor.right - width : anchor.left
    Object.assign(panel.style, {
      left: `${Math.max(left + edge, Math.min(start, right - width - edge))}px`,
      top: openAbove ? 'auto' : `${anchor.bottom + gap}px`,
      bottom: openAbove ? `${clientHeight - anchor.top + gap}px` : 'auto',
    })
    panel.style.setProperty('--available-height', `${Math.max(0, openAbove ? above : below)}px`)
  }, [])
  useEffect(() => {
    function reposition() {
      if (popup.current?.matches(':popover-open')) positionPopup()
    }
    const viewport = window.visualViewport
    // The panel becomes measurable after beforetoggle and can grow as options arrive.
    const observer = new ResizeObserver(reposition)
    observer.observe(popup.current)
    window.addEventListener('scroll', reposition, { passive: true })
    window.addEventListener('resize', reposition)
    viewport?.addEventListener('scroll', reposition, { passive: true })
    viewport?.addEventListener('resize', reposition)
    return () => {
      observer.disconnect()
      window.removeEventListener('scroll', reposition)
      window.removeEventListener('resize', reposition)
      viewport?.removeEventListener('scroll', reposition)
      viewport?.removeEventListener('resize', reposition)
    }
  }, [positionPopup])
  return { popupId, trigger, popup, positionPopup }
}

function nextIndex(key, index, count) {
  return key === 'Home' ? 0 : key === 'End' ? count - 1
    : key === 'ArrowDown' ? (index + 1) % count : index <= 0 ? count - 1 : index - 1
}

export default function Dropdown({ label, summary, children, options, value, onChange, describedBy, placeholder, onOpen, optionStatus }) {
  const { popupId, trigger, popup, positionPopup } = useDropdownPosition()

  const search = useRef(null)
  // Keep the searchable name independent of optional content such as avatar initials.
  const selected = options?.find(([id]) => id === value)
  const name = selected?.[1] ?? placeholder

  function choose(id) {
    popup.current.hidePopover()
    trigger.current.focus({ preventScroll: true })
    if (id !== value) onChange(id)
  }

  // A key can open the menu before the last page of choices arrives.
  const deferred = useRef([])
  useEffect(() => {
    if (optionStatus || !deferred.current.length) return
    const keys = deferred.current.splice(0)
    const panel = popup.current
    if (!panel.matches(':popover-open') || document.activeElement !== trigger.current) return
    let index = -1
    for (const { key, at } of keys) {
      if (key.length === 1) {
        search.current = dropdownSearch(options, search.current, key, at)
        index = search.current?.index ?? -1
      } else {
        search.current = null
        index = nextIndex(key, index, options.length)
      }
    }
    panel.querySelectorAll('button:enabled')[index]?.focus()
  }, [optionStatus, options, popup, trigger])

  function navigate(event) {
    const keys = ['ArrowDown', 'ArrowUp', 'Home', 'End']
    const typing = options && event.key.length === 1 &&
      !event.ctrlKey && !event.metaKey && !event.altKey
    if (!typing && !keys.includes(event.key)) return
    const panel = popup.current
    if (optionStatus) {
      if (event.key === ' ' && !deferred.current.length) return
      event.preventDefault()
      if (!panel.matches(':popover-open')) panel.showPopover()
      deferred.current.push({ key: event.key, at: Date.now() })
      return
    }
    const nextSearch = typing ? dropdownSearch(options, search.current, event.key, Date.now()) : null
    search.current = nextSearch
    if (typing && !nextSearch) return
    event.preventDefault()
    if (!panel.matches(':popover-open')) panel.showPopover()
    const choices = [...panel.querySelectorAll('button:enabled, input:enabled')]
    const index = choices.indexOf(event.target)
    choices[nextSearch?.index ?? nextIndex(event.key, index, choices.length)]?.focus()
  }

  return <>
    <button type="button" ref={trigger} popoverTarget={popupId} className="queue-status-trigger"
      aria-label={options ? label + ' · ' + name : undefined} aria-describedby={describedBy}
      onClick={() => trigger.current.focus({ preventScroll: true })} onKeyDown={navigate}>
      {options ? selected?.[2] ?? name : <>{label} · {summary}</>}
    </button>
    <fieldset ref={popup} id={popupId} popover="auto" className="queue-status-popup"
      onBeforeToggle={event => {
        if (event.newState === 'open') {
          positionPopup()
          onOpen?.()
        } else {
          search.current = null
          deferred.current = []
        }
      }}
      onKeyDown={navigate}>
      <legend className="visually-hidden">{label}</legend>
      {optionStatus ? <span role="status">{optionStatus}</span> : options ? options.map(([id, name, content]) => (
        <button type="button" key={id} aria-pressed={id === value} onClick={() => choose(id)}>{content ?? name}</button>
      )) : children}
    </fieldset>
  </>
}
