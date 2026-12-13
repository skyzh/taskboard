import React from 'react'
import { MarkdownInline } from './Markdown.jsx'
import { BoardLink } from './BoardNavigation.jsx'
import { decisionTicketHref } from './InboxReceiptActions.jsx'
import { goalTicketHref, projectHref } from './projectScope.js'
import { eventHref, profileName, states, taskHref, TaskLink } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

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
  if (wait?.reason && (!step || step === wait.reason || step === 'Waiting')) {
    return <p><strong>Blocker</strong> {wait.reason}</p>
  }
  return <p><strong>Next</strong> {step && step !== 'Waiting' ? step : 'Unknown'}
    {wait?.reason && <> · <strong>Blocker</strong> {wait.reason}</>}</p>
}

export default function Handoffs({ data, project }) {
  const handoffs = (data.handoffs || []).filter(card => card.completed)
  const { formatTimestamp } = useTimeZone()
  const waits = new Map(data.conditional.map(item => [item.ticket, item]))
  return <>
    <div className="briefing-note">
      {data.partial ? 'Partial coverage' : 'Updated'} · <time dateTime={data.observed_at}>{formatTimestamp(data.observed_at)}</time>
    </div>
    {!handoffs.length && <p>{data.partial ? 'No linked completions in the available records.' : 'No linked completions for ranked goals.'}</p>}
    {handoffs.map(card => {
      const result = card.completed
      const decision = data.decisions.find(item => item.ticket === card.ticket)
      const waiting = decision || card.next_step === 'Waiting for a decision' || card.next_step === 'Waiting on you'
      const status = waiting ? states.human_review : states[card.stage] || (card.stage === 'review' ? 'Review' : 'Unknown')
      return <article key={card.goal_ticket} className="handoff">
        <span className="report-rank" aria-label={`Rank ${card.rank ?? 'unknown'}`}>
          {card.rank == null ? '–' : String(card.rank).padStart(2, '0')}{card.tied && ' · Tied'}
        </span>
        <div>
          <TaskLink reference={card.goal_ticket} title={card.goal_title} detailHref={goalTicketHref(card.goal_ticket, project)} />
          <h3><BoardLink href={eventHref(result.event_id)}>
            <MarkdownInline text={result.note || result.title || result.ticket} links={false} />
          </BoardLink></h3>
          <div className="briefing-note">{result.ticket} · <time dateTime={result.at}>{formatTimestamp(result.at)}</time></div>
          {card.ticket ? <>
            <p><strong>{profileName(card.owner, card.owner_profile) || 'Unassigned'} · {card.reopened && 'Reopened · '}{status}</strong>
              {' · '}<Ticket {...card} project={project} /></p>
            {decision ? <p><strong>Next</strong> <BoardLink href={decisionTicketHref({ key: card.ticket, decision_request_id: decision.ask_id }, project)}>
              Answer this decision</BoardLink> · <MarkdownInline text={decision.question} links={false} /></p>
              : waiting ? <p><strong>Next</strong> Await a decision on <MarkdownInline text={card.title} links={false} /></p>
                : <NextAction card={card} wait={waits.get(card.ticket)} />}
          </> : <p>No open linked task</p>}
        </div>
      </article>
    })}
  </>
}
