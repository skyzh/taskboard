import React from 'react'
import { MarkdownInline } from './Markdown.jsx'
import { BoardLink } from './BoardNavigation.jsx'
import { decisionTicketHref } from './InboxReceiptActions.jsx'
import { goalsHref, goalTicketHref, projectHref } from './projectScope.js'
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
    return <p><strong>Waiting</strong> {wait.reason}</p>
  }
  return <p><strong>Next</strong> {step && step !== 'Waiting' ? step : 'Unknown'}
    {wait?.reason && <> · <strong>Waiting</strong> {wait.reason}</>}</p>
}

function groupRows(data, goals) {
  const groups = { 'At risk': [], 'High priority': [], 'Waiting for a decision': [], 'Waiting on others': [],
    'In progress': [], Ready: [], Parked: [], 'Latest completion': [] }
  const risks = new Map((goals || []).filter(goal => goal.state === 'open' && ['at_risk', 'overdue'].includes(goal.health_status))
    .map(goal => [goal.ticket || goal.goal_id, goal]))
  const urgent = new Map((data.urgent || []).map(item => [item.ticket, item]))
  const decisions = new Map(data.decisions.map(item => [item.ticket, item]))
  for (const card of data.handoffs || []) {
    const risk = risks.get(card.goal_ticket)
    risks.delete(card.goal_ticket)
    if (!card.ticket && !card.completed && !risk) continue
    const high = urgent.delete(card.ticket)
    const decision = decisions.get(card.ticket)
    const pending = decision || card.next_step === 'Waiting for a decision' || card.next_step === 'Waiting on you'
    const parent = card.stages?.at(-2)
    const group = risk ? 'At risk' : high ? 'High priority' : !card.ticket ? 'Latest completion'
      : pending ? 'Waiting for a decision' : parent || card.stage === 'waiting' ? 'Waiting on others'
        : card.stage === 'parked' ? 'Parked' : card.stage === 'ready' ? 'Ready' : 'In progress'
    groups[group].push({ card, decision, pending, parent, risk })
  }
  for (const risk of risks.values()) {
    groups['At risk'].push({ card: { goal_ticket: risk.ticket, goal_title: risk.title }, risk })
  }
  for (const item of urgent.values()) groups['High priority'].push({ card: { ...item, next_step: item.step } })
  return groups
}

function Goal({ card, project, risk }) {
  if (!card.goal_ticket) return risk ? <BoardLink href={goalsHref(project, risk.goal_id)}>{risk.title}</BoardLink>
    : <Ticket {...card} project={project} />
  return <TaskLink reference={card.goal_ticket} title={card.goal_title} detailHref={goalTicketHref(card.goal_ticket, project)} />
}

export default function Handoffs({ data, project, goals }) {
  const { formatTimestamp } = useTimeZone()
  const waits = new Map(data.conditional.map(item => [item.ticket, item]))
  const groups = groupRows(data, goals)
  const partial = data.partial || !goals || !data.urgent
  return <>
    <div className="briefing-note">
      {partial ? 'Partial coverage' : 'Updated'} · <time dateTime={data.observed_at}>{formatTimestamp(data.observed_at)}</time>
    </div>
    {Object.entries(groups).map(([label, rows]) => rows.length > 0 && <section key={label}>
      <h2>{label}</h2>
      {label === 'High priority' && <p className="briefing-note">Ready and In progress tasks only</p>}
      {rows.map(({ card, decision, pending, parent, risk }) => {
        const status = pending ? states.human_review : card.stage === 'review' ? 'Review' : states[card.stage]
        const result = card.completed
        return <article key={card.goal_ticket || risk?.goal_id || card.ticket} className="handoff">
          {card.rank != null && <span className="report-rank" aria-label={`Rank ${card.rank}`}>
            {String(card.rank).padStart(2, '0')}{card.tied && ' · Tied'}
          </span>}
          <div>
            <h3><Goal card={card} project={project} risk={risk} /></h3>
            {risk?.assessment?.reason && <p>{risk.assessment.reason}</p>}
            {parent && <p><Ticket ticket={parent.ticket} project={project} /> depends on <Ticket ticket={card.ticket} project={project} /></p>}
            {card.ticket ? <>
              <p><strong>{profileName(card.owner, card.owner_profile) || 'Unassigned'}{card.reopened && ' · Reopened'}
                {status && status !== label && ' · ' + status}</strong>
                {card.goal_ticket && <> · <Ticket {...card} project={project} /></>}</p>
              {decision ? <p><BoardLink href={decisionTicketHref({ key: card.ticket, decision_request_id: decision.ask_id }, project)}>
                Answer this decision</BoardLink></p>
                : pending ? <p>Waiting for a decision</p> : <NextAction card={card} wait={waits.get(card.ticket)} />}
            </> : risk && <p><strong>{profileName(risk.owner, risk.owner_profile || risk.profile) || 'Unassigned'}</strong>
              {' · '}{risk.assessment?.next_action || 'No next action reported'}</p>}
            {result && <p className="briefing-note">Latest completion · <time dateTime={result.at}>{formatTimestamp(result.at)}</time>
              {' · '}<BoardLink href={eventHref(result.event_id)}>
                <MarkdownInline text={result.note || result.title || result.ticket} links={false} />
              </BoardLink></p>}
          </div>
        </article>
      })}
    </section>)}
    {!Object.values(groups).some(rows => rows.length) && <p>{partial ? 'No linked completions or actions in the available records.'
      : 'No linked completions or current priorities to show.'}</p>}
  </>
}
