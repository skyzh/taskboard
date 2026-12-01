import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import {
  ActivityMark, AssigneeAvatar, EvidenceLinks, LoadMore, OutcomeNote, ResourceStatus, TaskLink,
  eventHref, profileName, taskLabel,
} from './shared.jsx'
import { TaskRows } from './WorkRow.jsx'
import { activityHeadline, briefSourceText } from './workCopy.js'
import { ReportTime, useReportDay } from './ReportTime.jsx'
import { MarkdownInline } from './Markdown.jsx'
import { useTimeZone } from './timeZone.js'

const dayLabel = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeZone: 'UTC' })
const shortDay = new Intl.DateTimeFormat('en-US', { month: 'numeric', day: 'numeric', timeZone: 'UTC' })
const overviewPages = { now: data => data.now, decisions: data => data.decisions }

function ActivitySection({ id, title, field, overview, revision, empty, project, allProjects }) {
  const firstPage = overview.data?.[field]
  const page = useLoadedPages('/overview', allProjects ? { scope: 'all' } : { project }, revision, {
    cursorParam: `${field}_before`, readPage: overviewPages[field], firstPage, enabled: Boolean(firstPage && !overview.pending),
  })
  const rows = page.data
  const label = field === 'now' ? 'active tasks' : 'tasks needing a decision'
  return (
    <section className="feed-section overview" aria-labelledby={id}>
      <h2 id={id} tabIndex={-1}>{title}</h2>
      <ResourceStatus resource={overview.error ? overview : page} label={label} />
      <TaskRows items={rows?.items} label={title} />
      {rows?.items.length === 0 && <p className="section-message">{empty}</p>}
      <LoadMore page={page} label={label} />
    </section>
  )
}

export function Overview({ resource, revision, project, allProjects }) {
  return (
    <>
      <ActivitySection
        id="now-title" title="Now" field="now" overview={resource} revision={revision} project={project} allProjects={allProjects}
        empty="No active tasks."
      />
      <ActivitySection
        id="decisions-title" title="Needs a decision" field="decisions" overview={resource}
        revision={revision} project={project} allProjects={allProjects} empty="No pending decisions."
      />
    </>
  )
}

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
    <li className="outcome-row" id={`event-${latest.id}-outcome`} tabIndex={-1}>
      <div className="outcome-compact">
        <ActivityMark event={latest} />
        <div>
          <div className="outcome-title">
            <TaskLink reference={latest.task_key} id={latest.task_id} title={latest.task_title} />
          </div>
          <p className="outcome-meta">{latest.label}{choice && <> · <strong><MarkdownInline text={choice} /></strong></>}</p>
        </div>
        <span className="outcome-meta outcome-time">
          {profileName(latest.actor, latest.actor_profile)}
          <BoardLink href={eventHref(latest.id)}><ReportTime at={latest.at} linked /></BoardLink>
        </span>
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
  if (!name) return null
  return (
    <span className="outcome-actor">
      <AssigneeAvatar name={name} url={event.actor_profile?.avatar_url} inline />
      <span>{name}</span>
    </span>
  )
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
            Original ticket <TaskLink reference={peer.source_ticket.key} title={peer.source_ticket.title} />
          </p>}
          <EvidenceLinks links={[...links.values()]} />
        </div>
        <span className="outcome-meta outcome-time">
          <OutcomeActor event={delivered} />
          <BoardLink href={eventHref(latest.id)}><ReportTime at={latest.at} linked /></BoardLink>
        </span>
      </div>
      {details.length === 1 ? (
        <OutcomeNote event={latest} headline={result} disclosure="outcome-details" withEvidence={false} choiceShown />
      ) : <details className="outcome-details">
        <summary aria-label={`Full details for T-${latest.task_id}`}>Full details</summary>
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
      </details>}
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

function OutcomeWeek({ week, openDay }) {
  return (
    <ol className="outcome-week" role="list" aria-label="Outcome counts for the last seven days">
      {week.map(({ day, count }) => (
        <li key={day}>
          <button type="button" data-level={Math.min(count, 3)} onClick={() => openDay(day)}
            aria-label={`${dayLabel.format(new Date(day))}, ${count} ${count === 1 ? 'outcome' : 'outcomes'}`}>
            <time dateTime={day}>{shortDay.format(new Date(day))}</time>
            <strong>{count}</strong>
          </button>
        </li>
      ))}
    </ol>
  )
}

export function Outcomes({ revision, owner, project, allProjects, showWeek = false }) {
  const { timeZone, formatDay } = useTimeZone()
  const today = useReportDay()
  const [selection, setSelection] = useState(null)
  const filters = { dri: owner, ...(allProjects ? { scope: 'all' } : { project }), time_zone: timeZone }
  const countRemaining = !owner && !showWeek
  const page = useLoadedPages('/outcomes', { ...filters, order: 'newest',
    ...(countRemaining && { remaining_count: true }) }, revision)
  const weekPath = showWeek ? queryPath('/outcomes/days', { ...filters, week_ending: today }) : null
  const week = useResource(weekPath, revision).data?.week
  const selected = selection?.path === weekPath && week?.find(item => item.day === selection.day)
  const selectedDay = selected?.day
  const groups = new Map()
  for (const event of page.data?.items || []) {
    const day = formatDay(event.at)
    if (!groups.has(day)) groups.set(day, [])
    groups.get(day).push(event)
  }
  if (selected && (selected.count === 0 || (page.data && page.data.next_cursor == null)) && !groups.has(selectedDay)) {
    groups.set(selectedDay, [])
  }
  const onContinue = useOutcomeContinuation(page)
  const Row = owner ? OutcomeSummary : OutcomeRow
  const selectedDayLoaded = groups.has(selectedDay)
  const jumpToDay = selectedDay && selection.focus
  useEffect(() => {
    if (!jumpToDay) return
    if (selectedDayLoaded) {
      document.getElementById(`outcomes-${selectedDay}`)?.focus()
      setSelection(current => ({ ...current, focus: false }))
    } else {
      page.loadMore?.()
    }
  }, [jumpToDay, selectedDay, selectedDayLoaded, page.loadMore])
  function openDay(day) {
    setSelection({ day, path: weekPath, focus: true })
  }

  return (
    <section className="feed-section outcomes" aria-labelledby="outcomes-title">
      <h2 id="outcomes-title" tabIndex={owner ? undefined : -1}>{owner ? 'Recent outcomes' : 'Outcomes'}</h2>
      {week && <OutcomeWeek week={week} openDay={openDay} />}
      <ResourceStatus resource={page} label="outcomes" />
      {!groups.size && page.data && <p className="section-message">No outcomes yet.</p>}
      {groups.size > 0 && <ol className="outcome-list" role="list">
        {[...groups].sort(([left], [right]) => right.localeCompare(left)).map(([day, events]) => (
          <React.Fragment key={day}>
            <li className="outcome-day" role="presentation">
              <h3 id={`outcomes-${day}`} tabIndex={-1}><ActivityDate day={day} /></h3>
              {!events.length && <p className="section-message">No outcomes for this day.</p>}
            </li>
            {events.map(event => <Row key={event.id} events={[event]} />)}
          </React.Fragment>
        ))}
      </ol>}
      <LoadMore page={page} label="outcomes" onActivate={onContinue}
        remainingCount={countRemaining ? page.data?.remaining_count : undefined} />
    </section>
  )
}
