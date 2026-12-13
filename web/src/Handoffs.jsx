import React, { useEffect, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { attentionTicketHref, decisionTicketHref } from './InboxReceiptActions.jsx'
import { projectHref } from './projectScope.js'
import { AssigneeAvatar, eventHref, profileName, taskHref, TaskLink } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

const stages = {
  requested: 'Requested', ready: 'Ready', in_progress: 'In progress', review: 'Review',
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

function Stage({ item, current, project }) {
  const { formatTimestamp } = useTimeZone()
  const [pulseAt, setPulseAt] = useState(null)
  useEffect(() => {
    const age = Date.now() - Date.parse(item.at)
    if (!current || !item.live || !item.event_id || !(age >= 0 && age < 180000)) return
    setPulseAt(item.at)
    const timer = setTimeout(() => setPulseAt(null), 180000 - age)
    return () => clearTimeout(timer)
  }, [current, item.live, item.at, item.event_id])
  const name = profileName(item.owner, item.owner_profile) || 'Unknown'
  const content = <>
    <AssigneeAvatar name={name} kind={item.owner_profile?.kind} url={item.owner_profile?.avatar_url} large />
    <strong>{name}</strong>
    <span>{stages[item.stage] || 'Unknown'}</span>
    {item.at ? <time dateTime={item.at}>{formatTimestamp(item.at)}</time> : <small>Update time unavailable</small>}
  </>
  return <li aria-current={current ? 'step' : undefined} className={current && item.live && item.event_id && pulseAt && pulseAt === item.at ? 'live' : undefined}>
    {item.event_id || item.ticket
      ? <BoardLink href={item.event_id ? eventHref(item.event_id) : projectHref(taskHref(undefined, item.ticket), project || 'all')}>{content}</BoardLink>
      : <div>{content}</div>}
  </li>
}

function NeedsYou({ needs, project }) {
  const available = needs?.status === 'available'
  const items = available ? needs.items : []
  if (!items.length) return <p>Needs you · {available && !needs.partial ? 'None' : 'Unknown'}</p>
  return <section className="viewer-actions">
    <strong>Needs you · {items.length}{needs.partial && ' · Partial coverage'}</strong>
    {items.map(item => <p key={`${item.kind}-${item.ticket}-${item.ask_id}`}>
      <BoardLink href={item.kind === 'decision'
        ? decisionTicketHref({ key: item.ticket, decision_request_id: item.ask_id }, project)
        : attentionTicketHref(undefined, item.ticket, item.ask_id, project)}>
        {item.ticket} · {item.question}
      </BoardLink>
    </p>)}
  </section>
}

export default function Handoffs({ data, project }) {
  const { handoffs = [], working } = data
  const { formatTimestamp } = useTimeZone()
  const people = working?.status === 'available' ? working.items : null
  const waits = new Map(data.conditional.map(item => [item.ticket, item]))
  const recent = handoffs.filter(card => card.at && card.event_id)
    .sort((a, b) => Date.parse(b.at) - Date.parse(a.at))
  return <>
    <div className="briefing-note">{data.partial ? 'Partial coverage' : 'Observed'} · <time dateTime={data.observed_at}>{formatTimestamp(data.observed_at)}</time></div>
    {people?.length ? <details className="working-now">
      <summary>{people.length} working</summary>
      {people.map(item => <div key={item.owner}>
        {profileName(item.owner, item.owner_profile)} · <time dateTime={item.observed_at}>{formatTimestamp(item.observed_at)}</time>
        {item.ticket && <> · <Ticket {...item} project={project} /></>}
      </div>)}
    </details> : <span className="briefing-note">{people ? '0 working' : 'Working · Unknown'}</span>}
    <NeedsYou needs={data.needs_you} project={project} />
    {!handoffs.length ? <p>Next ranked Goal · Unknown</p> : <>
      <div className="ranked-work">
        {handoffs.map(card => {
          const wait = waits.get(card.ticket)
          return <article key={card.goal_ticket} className="handoff">
            <div className="briefing-note">Rank {card.rank ?? 'unknown'}{card.tied && ' · Tied'}</div>
            <h3><Ticket ticket={card.goal_ticket} title={card.goal_title} project={project} /></h3>
            <Ticket {...card} project={project} />
            {card.stages.length > 0 ? <ol className="handoff-track">
              {card.stages.map((item, i) => <Stage key={item.event_id ?? i} item={item}
                current={i === card.stages.length - 1} project={project} />)}
            </ol> : <p>Owner unknown</p>}
            <NextAction card={card} wait={wait} />
          </article>
        })}
      </div>
      {recent.length > 0 && <section className="recent-handoffs">
        <h3>Latest activity by Goal</h3>
        {recent.map(card => <BoardLink key={card.goal_ticket} href={eventHref(card.event_id)}>
          <span>{card.ticket} · {card.title}</span>
          <span>{stages[card.stage] || 'Unknown'}</span>
          <time dateTime={card.at}>{formatTimestamp(card.at)}</time>
        </BoardLink>)}
      </section>}
    </>}
  </>
}
