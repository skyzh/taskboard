import React, { useEffect, useRef, useState } from 'react'
import { NavigationLabel, NavigationLink } from './BoardNavigation.jsx'
import { watchBoardSections } from './sectionIndex.js'

export default function SectionIndex({ sections, hrefFor, label, headingsReady = true, revealActive = false }) {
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
    const visible = container.getBoundingClientRect()
    const link = active.getBoundingClientRect()
    if (link.left < visible.left) container.scrollBy({ left: link.left - visible.left })
    else if (link.right > visible.right) container.scrollBy({ left: link.right - visible.right })
  }, [current, revealActive])

  if (!sections.length) return null
  return (
    <nav ref={nav} className="section-index" aria-label={label}>
      {sections.map(({ id, title, count }) => (
        <NavigationLink key={id} href={hrefFor(id)} aria-current={current === id ? 'location' : undefined}>
          <NavigationLabel>{title}</NavigationLabel>{count != null && <span className="index-count">{count}</span>}
        </NavigationLink>
      ))}
    </nav>
  )
}
