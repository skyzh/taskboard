import React from 'react'
import { Eye } from 'lucide-react'
import InlineMedia from './InlineMedia.jsx'
import PriorityCue from './PriorityCue.jsx'
import RequestKind from './RequestKind.jsx'
import './compactWorkLine.css'

export default function CompactWorkLine({ kind, hasChoices, title, priority, detail, time, actions }) {
  return <div className="compact-work-line">
    <div className="compact-work-copy">
      <div className="compact-work-heading">
        {kind === 'watched' ? <span className="request-kind">
          <InlineMedia><Eye size={14} aria-hidden="true" /></InlineMedia>Watched
        </span> : <RequestKind kind={kind} hasChoices={hasChoices} />}
        <div className="compact-work-title">{title}</div>
        <PriorityCue priority={priority} />
      </div>
      {detail && <div className="compact-work-detail">{detail}</div>}
    </div>
    {(time || actions) && <div className="compact-work-rail">{time}{actions}</div>}
  </div>
}
