import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { goalTicketHref, projectFilters } from './projectScope.js'
import { taskHref } from './shared.jsx'

export default function GoalTicketNavigation({ ticket, project, current }) {
  if (!ticket) return null
  const goal = goalTicketHref(ticket, project)
  const original = `${taskHref(ticket)}?${new URLSearchParams(projectFilters(project))}`
  return <nav className="board-section-views goal-ticket-navigation" aria-label="Goal and ticket views">
    {current === 'goal' ? <span aria-current="page">Goal</span> : <BoardLink href={goal}>Goal</BoardLink>}
    {current === 'ticket' ? <span aria-current="page">Ticket</span> : <BoardLink href={original}>Ticket</BoardLink>}
  </nav>
}
