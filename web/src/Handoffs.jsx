import React, { useEffect, useRef, useState } from 'react'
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
    {item.at && <time dateTime={item.at}>{formatTimestamp(item.at)}</time>}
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
  return <details>
    <summary>Needs you · {items.length}{needs.partial && ' · Partial coverage'}</summary>
    {items.map(item => <p key={`${item.kind}-${item.ticket}-${item.ask_id}`}>
      <BoardLink href={item.kind === 'decision'
        ? decisionTicketHref({ key: item.ticket, decision_request_id: item.ask_id }, project)
        : attentionTicketHref(undefined, item.ticket, item.ask_id, project)}>
        {item.ticket} · {item.question}
      </BoardLink>
    </p>)}
  </details>
}

export default function Handoffs({ data, project }) {
  const { handoffs = [], working } = data
  const [index, setIndex] = useState(0)
  const touch = useRef(null)
  const { formatTimestamp } = useTimeZone()
  const position = index < handoffs.length ? index : 0
  const card = handoffs[position]
  const people = working?.status === 'available' ? working.items : null
  function move(delta) {
    setIndex((position + delta + handoffs.length) % handoffs.length)
  }
  return <>
    {people?.length ? <details className="working-now">
      <summary>{people.length} working</summary>
      {people.map(item => <div key={item.owner}>
        {profileName(item.owner, item.owner_profile)} · <time dateTime={item.observed_at}>{formatTimestamp(item.observed_at)}</time>
        {item.ticket && <> · <Ticket {...item} project={project} /></>}
      </div>)}
    </details> : <span className="briefing-note">{people ? '0 working' : 'Working · Unknown'}</span>}
    <NeedsYou needs={data.needs_you} project={project} />
    {!card ? <p>Next ranked Goal · Unknown</p> : <>
      <article className="handoff" aria-live="polite"
        onTouchStart={event => { touch.current = event.touches[0] }}
        onTouchCancel={() => { touch.current = null }}
        onTouchEnd={event => {
          if (!touch.current || handoffs.length < 2) return
          const end = event.changedTouches[0]
          const dx = end.clientX - touch.current.clientX
          if (Math.abs(dx) > Math.max(50, Math.abs(end.clientY - touch.current.clientY))) move(-Math.sign(dx))
        }}>
        <div className="briefing-note">Rank {card.rank ?? 'unknown'}{card.tied && ' · Tied'} · Goal</div>
        <h3><Ticket ticket={card.goal_ticket} title={card.goal_title} project={project} /></h3>
        <Ticket {...card} project={project} />
        {card.stages.length > 0 && <ol className="handoff-track">
          {card.stages.map((item, i) => <Stage key={item.event_id ?? i} item={item}
            current={i === card.stages.length - 1} project={project} />)}
        </ol>}
        <p><strong>{profileName(card.owner, card.owner_profile) || 'Unknown'} · {stages[card.stage] || 'Unknown'}</strong></p>
        <p>Next · {card.next_step || 'Unknown'}</p>
      </article>
      {handoffs.length > 1 && <div className="handoff-nav">
        <button type="button" aria-label="Previous handoff" onClick={() => move(-1)}>‹</button>
        <span>{position + 1} of {handoffs.length}</span>
        <button type="button" aria-label="Next handoff" onClick={() => move(1)}>›</button>
      </div>}
    </>}
  </>
}
