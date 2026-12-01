import React, { useEffect, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { watchBoardSections } from './sectionIndex.js'

export default function SectionIndex({ sections, hrefFor, label, headingsReady = true }) {
  const nav = useRef(null)
  const [current, setCurrent] = useState(null)
  const anchors = sections.map(({ id }) => id).join(' ')
  useEffect(() => {
    if (headingsReady && nav.current) return watchBoardSections(nav.current, setCurrent)
  }, [headingsReady, anchors])

  if (!sections.length) return null
  return (
    <nav ref={nav} className="section-index" aria-label={label}>
      {sections.map(({ id, title, count }) => (
        <BoardLink key={id} href={hrefFor(id)} aria-current={current === id ? 'location' : undefined}>
          {title}{count != null && <span className="index-count">{count}</span>}
        </BoardLink>
      ))}
    </nav>
  )
}
