import React from 'react'
import { NavigationLabel, NavigationLink, useBoardLocation } from './BoardNavigation.jsx'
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

export function TicketDetailHeading({ ticket, backLink, goalLabel, kind, actions, titleId, longTitle, children }) {
  return <>
    <div className="ticket-heading-meta">
      <p className="detail-meta">
        <span className="ticket-id">{ticket}</span>
        {goalLabel && <span className="ticket-heading-kind">{goalLabel}</span>}
      </p>
      {backLink}
      {actions && <div className="ticket-heading-controls">{actions}</div>}
    </div>
    <h1 id={titleId} className={`record-ticket-title${longTitle ? ' long-ticket-title' : ''}`}>{children}</h1>
    {kind && <p className="ticket-heading-kind detail-meta">{kind}</p>}
  </>
}

export function showPendingTicketNavigation(resource) {
  const error = resource.error ?? resource.retryError
  return Boolean(resource.pending || error) && ![401, 403, 404].includes(error?.status)
}

export default function TicketDetailNavigation({ ticket, currentHref, hasGoal, current, graphHref, graph }) {
  const board = useBoardLocation()
  const goal = hasGoal ?? Boolean(ticket && board?.location?.state?.goalTicket === ticket)
  const linkState = board && goal && ticket ? { state: { goalTicket: ticket } } : {}
  const views = [
    ['ticket', 'Ticket', currentHref],
    ...(goal ? [['goal', 'Goal', `${currentHref}&view=goal`]] : []),
    ...(graphHref ? [['graph', 'Graph', graphHref]] : []),
    ['progression', 'Progression', `${currentHref}&view=progression`],
    ['history', 'History', historyHref(currentHref)],
  ]
  return <nav className="board-section-views ticket-detail-navigation" aria-label="Ticket views">
    {views.map(([key, label, href]) => key === (graph ? 'graph' : current)
      ? <span key={key} className="navigation-link" aria-current="page"><NavigationLabel>{label}</NavigationLabel></span>
      : <NavigationLink key={key} href={href} {...linkState}><NavigationLabel>{label}</NavigationLabel></NavigationLink>)}
  </nav>
}
