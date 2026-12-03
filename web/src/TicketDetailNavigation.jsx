import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { historyHref } from './RecordHistory.jsx'
import { projectFilters } from './projectScope.js'
import { taskHref } from './shared.jsx'

export function ticketDetailHref(ticket, context, project) {
  const source = new URLSearchParams(context)
  const params = new URLSearchParams(projectFilters(project))
  for (const key of ['from-search', 'search-type', 'search-project',
    'decision-scope', 'decision-request', 'attention-request', 'agent', 'from', 'status', 'sort']) {
    for (const value of source.getAll(key)) params.append(key, value)
  }
  return `${taskHref(ticket)}?${params}`
}

export function TicketDetailHeading({ ticket, backLink, kind, actions, titleId, longTitle, children }) {
  return <>
    <div className="ticket-heading-meta">
      <p className="detail-meta"><span className="ticket-id">{ticket}</span></p>
      {backLink}
      {actions && <div className="ticket-heading-controls">{actions}</div>}
    </div>
    <h1 id={titleId} className={`record-ticket-title${longTitle ? ' long-ticket-title' : ''}`}>{children}</h1>
    {kind && <p className="ticket-heading-kind detail-meta">{kind}</p>}
  </>
}

export default function TicketDetailNavigation({ currentHref, hasGoal, current }) {
  const views = [
    ['ticket', 'Ticket', currentHref],
    ...(hasGoal ? [['goal', 'Goal', `${currentHref}&view=goal`]] : []),
    ['progression', 'Progression', `${currentHref}&view=progression`],
    ['history', 'History', historyHref(currentHref)],
  ]
  return <nav className="board-section-views ticket-detail-navigation" aria-label="Ticket views">
    {views.map(([key, label, href]) => key === current
      ? <span key={key} aria-current="page">{label}</span>
      : <BoardLink key={key} href={href}>{label}</BoardLink>)}
  </nav>
}
