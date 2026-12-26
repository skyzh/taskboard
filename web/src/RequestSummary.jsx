import React from 'react'
import { MarkdownInline } from './Markdown.jsx'

function singleLine(text) {
  return text?.replace(/\s*\n\s*/g, ' ')
}

// The surrounding link opens the full request. Keep both lines in its accessible name.
export default function RequestSummary({ ticket, title, detail }) {
  const preview = detail && detail.trim().split(/\r?\n\s*\r?\n/, 1)[0]
  return <span className="request-lines">
    <span className="request-lines-title">
      {ticket && <><span className="ticket-id">{ticket}</span>{' '}</>}
      <MarkdownInline text={singleLine(title)} links={false} />
    </span>
    {preview && preview !== title && <span className="request-lines-detail">
      <MarkdownInline text={singleLine(preview)} links={false} />
    </span>}
  </span>
}
