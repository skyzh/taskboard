import React, { cloneElement, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import './buttonTooltip.css'

export default function ButtonTooltip({ content, children, className }) {
  const id = useId()
  const trigger = useRef(null)
  const popup = useRef(null)
  const touch = useRef(false)
  const [open, setOpen] = useState(false)
  const describedBy = [children.props['aria-describedby'], id].filter(Boolean).join(' ')

  useLayoutEffect(() => {
    if (!open) return
    function place() {
      const anchor = trigger.current.getBoundingClientRect()
      const tip = popup.current
      const margin = 8
      const width = document.documentElement.clientWidth
      const height = window.innerHeight
      if (anchor.bottom < 0 || anchor.top > height || anchor.right < 0 || anchor.left > width) {
        setOpen(false)
        return
      }
      const left = Math.max(margin, Math.min(anchor.left + (anchor.width - tip.offsetWidth) / 2,
        width - tip.offsetWidth - margin))
      const top = anchor.bottom + tip.offsetHeight + margin <= height || anchor.top < tip.offsetHeight + margin
        ? anchor.bottom : anchor.top - tip.offsetHeight
      tip.style.left = `${left}px`
      tip.style.top = `${top}px`
    }
    place()
    window.addEventListener('scroll', place, true)
    window.addEventListener('resize', place)
    return () => {
      window.removeEventListener('scroll', place, true)
      window.removeEventListener('resize', place)
    }
  }, [open, content])

  useEffect(() => {
    if (!open) return
    const close = () => setOpen(false)
    const dismissOutside = event => {
      if (!trigger.current?.contains(event.target) && !popup.current?.contains(event.target)) close()
    }
    const dismissOnEscape = event => {
      if (event.key === 'Escape') close()
    }
    document.addEventListener('pointerdown', dismissOutside)
    document.addEventListener('keydown', dismissOnEscape)
    return () => {
      document.removeEventListener('pointerdown', dismissOutside)
      document.removeEventListener('keydown', dismissOnEscape)
    }
  }, [open])

  return <span ref={trigger} className={className}
    onPointerEnter={event => {
      if (event.pointerType !== 'touch') setOpen(true)
    }}
    onPointerLeave={event => {
      if (event.pointerType !== 'touch' && !trigger.current.contains(document.activeElement)) setOpen(false)
    }}
    onPointerDownCapture={event => { touch.current = event.pointerType === 'touch' }}
    onPointerCancel={() => { touch.current = false }}
    onFocus={() => { if (!touch.current) setOpen(true) }}
    onBlur={() => setOpen(false)}
    onClick={() => {
      if (touch.current) setOpen(value => !value)
      else setOpen(true)
      touch.current = false
    }}>
    {cloneElement(children, { 'aria-describedby': describedBy })}
    {open ? createPortal(<span ref={popup} id={id} role="tooltip" className="button-tooltip">{content}</span>, document.body)
      : <span id={id} hidden>{content}</span>}
  </span>
}
