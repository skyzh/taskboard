import React from 'react'
import { MarkdownInline } from './Markdown.jsx'
import { BoardLink } from './BoardNavigation.jsx'
import { projectHref } from './projectScope.js'
import { eventHref, profileName, taskHref, TaskLink } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

const stages = {
  requested: 'Requested', ready: 'Up next', in_progress: 'In progress', review: 'Review',
  waiting: 'Waiting', parked: 'Parked', unknown: 'Unknown',
}

function Ticket({ ticket, title, project }) {
  return ticket ? <TaskLink reference={ticket} title={title}
    detailHref={projectHref(taskHref(undefined, ticket), project || 'all')} /> : 'Unknown'
}

function NextAction({ card, wait }) {
  const step = card.next_step?.trim()
  if (step === 'The peer result is ready for acknowledgment.') {
    const target = wait?.waiting_for?.length === 1 ? wait.waiting_for[0] : 'the peer result'
    const owner = profileName(card.owner, card.owner_profile)
    return <p><strong>Next</strong> {owner ? owner + ' to acknowledge ' + target : 'Acknowledge ' + target + ' · Owner unknown'}</p>
  }
  if (step === 'Waiting on you') return <p><strong>Next</strong> Your decision</p>
  if (step === 'Waiting for a decision') return <p><strong>Blocker</strong> Decision needed</p>
  if (wait?.reason && (!step || step === wait.reason || step === 'Waiting')) {
    return <p><strong>Blocker</strong> {wait.reason}</p>
  }
  return <p><strong>Next</strong> {step && step !== 'Waiting' ? step : 'Unknown'}
    {wait?.reason && <> · <strong>Blocker</strong> {wait.reason}</>}</p>
}

export default function Handoffs({ data, project }) {
  const { handoffs = [] } = data
  const { formatTimestamp } = useTimeZone()
  const waits = new Map(data.conditional.map(item => [item.ticket, item]))
  return <>
    <div className="briefing-note">
      {data.partial ? 'Partial coverage' : 'Updated'} · <time dateTime={data.observed_at}>{formatTimestamp(data.observed_at)}</time>
    </div>
    {!handoffs.length && <p>{data.partial ? 'No priorities in the available records.' : 'No ranked goals.'}</p>}
    {handoffs.map(card => {
      const result = card.completed
      return <article key={card.goal_ticket} className="handoff">
        <span className="report-rank" aria-label={`Rank ${card.rank ?? 'unknown'}`}>
          {card.rank == null ? '–' : String(card.rank).padStart(2, '0')}{card.tied && ' · Tied'}
        </span>
        <div>
          <h3>{result ? <BoardLink href={eventHref(result.event_id)}>
            <MarkdownInline text={result.note || result.title || result.ticket} links={false} />
          </BoardLink> : <Ticket ticket={card.goal_ticket} title={card.goal_title} project={project} />}</h3>
          {card.ticket ? <>
            <p><strong>{profileName(card.owner, card.owner_profile) || 'Unassigned'} · {card.reopened && 'Reopened · '}{stages[card.stage] || 'Unknown'}</strong>
              {' · '}<Ticket {...card} project={project} /></p>
            <NextAction card={card} wait={waits.get(card.ticket)} />
          </> : <p>No open linked task</p>}
          <div className="briefing-note">{result ? <>
            <Ticket ticket={card.goal_ticket} title={card.goal_title} project={project} />
            {' · '}{result.ticket} · <time dateTime={result.at}>{formatTimestamp(result.at)}</time>
          </> : 'No linked completion available'}</div>
        </div>
      </article>
    })}
  </>
}
