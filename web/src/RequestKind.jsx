import React from 'react'
import { CircleHelp, ClipboardCheck, Info, MessageCircle } from 'lucide-react'
import InlineMedia from './InlineMedia.jsx'

const kinds = {
  fyi: [Info, 'FYI'],
  ask: [MessageCircle, 'Ask'],
  request: [MessageCircle, 'Request'],
  question: [CircleHelp, 'Question'],
  decision: [CircleHelp, 'Decision'],
  review: [ClipboardCheck, 'Review'],
}

export default function RequestKind({ kind }) {
  const [Icon, label] = kinds[kind] || kinds.request
  return <span className="request-kind"><InlineMedia><Icon size={14} aria-hidden="true" focusable="false" /></InlineMedia>{label}</span>
}
