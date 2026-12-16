import React, { useEffect, useRef, useState } from 'react'
import { NavigationLabel, NavigationLink } from './BoardNavigation.jsx'
import { revealLink, watchBoardSections } from './sectionIndex.js'

export default function SectionIndex({ sections, hrefFor, label, headingsReady = true, revealActive = false, jump = false }) {
  const nav = useRef(null)
  const [current, setCurrent] = useState(null)
  const anchors = sections.map(({ id }) => id).join(' ')
  useEffect(() => {
    if (headingsReady && nav.current) return watchBoardSections(nav.current, setCurrent)
  }, [headingsReady, anchors])
  useEffect(() => {
    if (!revealActive || !current) return
    const container = nav.current
    const active = container?.querySelector('[aria-current="location"]')
    if (!active) return
    revealLink(container, active)
  }, [current, revealActive])

  if (!sections.length) return null
  return (
    <nav ref={nav} className="section-index" aria-label={label}
      onFocus={event => {
        const link = event.target.closest('a')
        if (link) revealLink(event.currentTarget, link)
      }}>
      {sections.map(({ id, title, count, icon }) => (
        <NavigationLink key={id} href={hrefFor(id)} onClick={jump ? event => {
          event.preventDefault()
          const heading = document.getElementById(id)
          heading?.focus({ preventScroll: true })
          heading?.scrollIntoView({ block: 'start' })
          // The first jump can pin the tabs and move the project picker into the row.
          requestAnimationFrame(() => requestAnimationFrame(() => {
            if (heading && document.activeElement === heading) heading.scrollIntoView({ block: 'start' })
          }))
        } : undefined} aria-current={current === id ? 'location' : undefined}>
          {icon}<NavigationLabel>{title}</NavigationLabel>{count != null && <span className="index-count">{count}</span>}
        </NavigationLink>
      ))}
    </nav>
  )
}
