import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { projectHref } from './projectScope.js'
import { BoardLink } from './BoardNavigation.jsx'
import DateCountStrip from './DateCountStrip.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import {
  ActivityMark, EvidenceLinks, InlineProfile, LoadMore, OutcomeNote, ResourceStatus, TaskLink,
  eventHref, profileName, taskLabel,
} from './shared.jsx'
import { activityHeadline, briefSourceText } from './workCopy.js'
import { ReportTime, useReportDay } from './ReportTime.jsx'
import { MarkdownInline } from './Markdown.jsx'
import { useTimeZone } from './timeZone.js'

const dayLabel = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeZone: 'UTC' })
export function ActivityDate({ day }) {
  return <time dateTime={day}>{dayLabel.format(new Date(day))}</time>
}

export function groupOutcomes(events) {
  const tasks = new Map()
  for (const event of events) {
    if (!tasks.has(event.task_id)) tasks.set(event.task_id, [])
    tasks.get(event.task_id).push(event)
  }
  return tasks
}

export function OutcomeSummary({ events }) {
  const latest = events[0]
  const choice = briefSourceText(latest.context?.choice)
  return (
    <li className="outcome-row profile-outcome-row" id={`event-${latest.id}-outcome`} tabIndex={-1}>
      <div className="outcome-title">
        <TaskLink reference={latest.task_key} id={latest.task_id} title={latest.task_title} />
      </div>
      <div className="task-row-meta outcome-meta">
        <span><ActivityMark event={latest} inline /> {latest.label}
          {choice && <> · <strong><MarkdownInline text={choice} /></strong></>}
        </span>
        <span>{profileName(latest.actor, latest.actor_profile)} <ReportTime at={latest.at} label="Outcome time" /></span>
      </div>
      <details className="outcome-details">
        <summary aria-label={`Outcome and evidence for ${taskLabel(latest.task_id, latest.task_key)}`}>Outcome and evidence</summary>
        <ol className="expanded-outcomes" role="list">
          {events.map(event => (
            <li key={event.id}>
              <p className="event-meta">
                <strong>{event.label}</strong>
                <span>{profileName(event.actor, event.actor_profile)}</span>
                <BoardLink href={eventHref(event.id)}><ReportTime at={event.at} linked /></BoardLink>
              </p>
              <OutcomeNote event={event} choiceShown={event.id === latest.id && Boolean(choice)} />
            </li>
          ))}
        </ol>
      </details>
    </li>
  )
}

function OutcomeActor({ event }) {
  const name = profileName(event.actor, event.actor_profile)
  return name ? <InlineProfile className="outcome-actor" name={name} kind={event.actor_profile?.kind} avatarUrl={event.actor_profile?.avatar_url} /> : null
}

export function OutcomeRow({ events }) {
  const latest = events[0]
  const peer = latest.peer_request_outcome
  const delivered = peer?.result || latest
  const details = events.flatMap(event => event.peer_request_outcome ? [
    { event: event.peer_request_outcome.result, label: 'Delivered result' },
    { event, label: 'Acknowledged' },
  ] : [{ event, label: event.label }])
  const links = new Map()
  for (const { event } of details) {
    for (const link of event.links) links.set(JSON.stringify([link.label, link.url]), link)
  }
  const result = activityHeadline(delivered)
  return (
    <li className="outcome-row" id={`event-${latest.id}-outcome`} tabIndex={-1}>
      <div className="outcome-compact">
        <ActivityMark event={latest} />
        <div>
          {(result || delivered.context?.choice) && <p className="outcome-note">
            {delivered.context?.choice && <strong><MarkdownInline text={delivered.context.choice} />{result && ' · '}</strong>}
            <MarkdownInline text={result} relatedTasks={delivered.related_tasks} />
          </p>}
          <div className="outcome-title">
            <TaskLink reference={latest.task_key} id={latest.task_id} title={latest.task_title} />
          </div>
          {peer?.source_ticket && <p className="outcome-meta">
            Peer request for <TaskLink reference={peer.source_ticket.key} title={peer.source_ticket.title} />
          </p>}
          <EvidenceLinks links={[...links.values()]} />
        </div>
        <span className="outcome-meta outcome-time">
          <OutcomeActor event={delivered} />
          <BoardLink href={eventHref(latest.id)}><ReportTime at={latest.at} linked /></BoardLink>
        </span>
      </div>
      {details.length === 1 ? (
        <OutcomeNote event={latest} headline={result} withEvidence={false} choiceShown />
      ) : <div className="outcome-details">
        <ol className="expanded-outcomes" role="list">
          {details.map(({ event, label }) => (
            <li key={event.id}>
              <p className="event-meta">
                <strong>{label}</strong>
                <OutcomeActor event={event} />
                <BoardLink href={eventHref(event.id)}><ReportTime at={event.at} linked /></BoardLink>
              </p>
              <OutcomeNote event={event} headline={event.id === delivered.id ? result : undefined}
                choiceShown={event.id === delivered.id} withEvidence={false} />
            </li>
          ))}
        </ol>
      </div>}
    </li>
  )
}

function useOutcomeContinuation(page) {
  const keyboard = useRef(null)
  useLayoutEffect(() => {
    if (!keyboard.current || page.pending) return
    const { button, index } = keyboard.current
    keyboard.current = null
    const firstAdded = page.data?.items[index]
    if (firstAdded && !button.isConnected && document.activeElement === document.body) {
      document.getElementById(`event-${firstAdded.id}-outcome`)?.focus()
    }
  }, [page.pending, page.data])
  return event => {
    if (event.detail === 0) keyboard.current = { button: event.currentTarget, index: page.data.items.length }
  }
}

export function Outcomes({ revision, owner, project, allProjects, agentReport = false, enabled = true }) {
  const { timeZone, formatDay } = useTimeZone()
  const today = useReportDay()
  const [selection, setSelection] = useState(null)
  const filters = {
    ...(agentReport ? { actor: owner } : { dri: owner }),
    ...(allProjects ? { scope: 'all' } : { project }),
    time_zone: timeZone,
  }
  const weekPath = agentReport ? queryPath('/outcomes/days', { ...filters, week_ending: today, week_days: 31 }) : null
  const weekResource = useResource(weekPath, revision)
  const week = weekResource.data?.week
  const selectedDay = selection?.path === weekPath ? selection.day : null
  const countRemaining = !owner && !agentReport
  const page = useLoadedPages('/outcomes', { ...filters, order: 'newest',
    ...(selectedDay && { day: selectedDay }), ...(countRemaining && { remaining_count: true }) }, revision, {
    enabled, ...(agentReport && { limit: 100 }), ...(countRemaining && { limit: 100, moreLimit: 20 }),
  })
  const groups = new Map()
  for (const event of page.data?.items || []) {
    const day = formatDay(event.at)
    if (!groups.has(day)) groups.set(day, [])
    groups.get(day).push(event)
  }
  const onContinue = useOutcomeContinuation(page)
  const Row = owner && !agentReport ? OutcomeSummary : OutcomeRow
  const history = agentReport && projectHref(`#activity?${new URLSearchParams({ actor: owner, action: 'outcome', detail: 'outcomes' })}`,
    allProjects ? 'all' : project)
  const dayHeading = useRef(null)
  useEffect(() => {
    if (selectedDay && selection.focus && !page.pending) {
      dayHeading.current?.focus()
      setSelection(current => ({ ...current, focus: false }))
    }
  }, [selectedDay, selection, page.pending])

  return (
    <section className="feed-section outcomes" aria-labelledby="outcomes-title">
      {agentReport && <span id="assignee-activity-title" tabIndex={-1} className="visually-hidden">Outcomes</span>}
      <h2 id="outcomes-title" tabIndex={-1}>{owner && !agentReport ? 'Recent outcomes' : 'Outcomes'}</h2>
      {weekResource.pending && !week && <span hidden data-section-loading="" />}
      {week && <DateCountStrip days={week} label="Daily outcome counts" countName="outcome"
        onSelect={day => setSelection({ day, path: weekPath, focus: true })} />}
      {selectedDay && <button type="button" onClick={() => setSelection(null)}>Show recent outcomes</button>}
      <ResourceStatus resource={page} label="outcomes" />
      {!groups.size && page.data && <p ref={dayHeading} tabIndex={-1} className="section-message">
        {selectedDay ? <>No outcomes for <ActivityDate day={selectedDay} />.</> : 'No outcomes yet.'}
      </p>}
      {groups.size > 0 && <ol className="outcome-list" role="list">
        {[...groups].sort(([left], [right]) => right.localeCompare(left)).map(([day, events]) => (
          <React.Fragment key={day}>
            <li className="outcome-day" role="presentation">
              <h3 ref={day === selectedDay ? dayHeading : null} id={`outcomes-${day}`} tabIndex={-1}><ActivityDate day={day} /></h3>
            </li>
            {events.map(event => <Row key={event.id} events={[event]} />)}
          </React.Fragment>
        ))}
      </ol>}
      {agentReport ? page.data?.next_cursor != null && <BoardLink href={history}>View all outcomes in Activity</BoardLink>
        : <LoadMore page={page} label="outcomes" onActivate={onContinue}
          remainingCount={countRemaining ? page.data?.remaining_count : undefined} />}
    </section>
  )
}
