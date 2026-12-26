import React from 'react'
import { CircleHelp, ClipboardCheck, Diamond, Eye, Info, MessageCircle } from 'lucide-react'
import InlineMedia from './InlineMedia.jsx'

const kinds = {
  fyi: [Info, 'FYI'],
  ask: [MessageCircle, 'Ask'],
  request: [MessageCircle, 'Request'],
  question: [CircleHelp, 'Question'],
  decision: [Diamond, 'Decision'],
  review: [ClipboardCheck, 'Review'],
  watched: [Eye, 'Watched'],
}

export function usesRequestSummary(kind, row) {
  return kind === 'fyi' || (kind === 'ask' && Boolean(row.effort || row.urgency_level))
}

export default function RequestKind({ kind, hasChoices, iconOnly }) {
  const displayKind = kind === 'ask' && hasChoices ? 'question' : kind
  const [Icon, label] = kinds[displayKind] || kinds.request
  return <span className="request-kind" data-request-kind={displayKind}>
    <InlineMedia><Icon size={14} aria-hidden="true" focusable="false" /></InlineMedia>
    {iconOnly ? <span className="visually-hidden">{label}</span> : label}
  </span>
}
