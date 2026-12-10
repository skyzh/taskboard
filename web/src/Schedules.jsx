import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { BackLink, BoardLink, useBoardNavigation, useContentTitle } from './BoardNavigation.jsx'
import { queryPath, request, useResource } from './data.js'
import { InlineProfile, ResourceStatus, TaskLink, Timestamp, profileName, scheduleDetailHref, schedulesHref, taskHref, taskLabel } from './shared.jsx'
import { goalTicketHref, projectTitle } from './projectScope.js'
import { MarkdownInline } from './Markdown.jsx'
import OverviewListRow from './OverviewListRow.jsx'
import { RecurringRunList } from './RecurringRuns.jsx'
import ReportsLayout from './ReportsLayout.jsx'

const scheduleStates = { active: 'Active', paused: 'Paused', canceled: 'Canceled' }
const runStates = {
  pending: 'Pending',
  canceled: 'Canceled',
  missed: 'Missed',
  completed_on_time: 'Completed on time',
  completed_late: 'Completed late',
}

export function asDeviceDate(value, precision = 16) {
  if (!value) return ''
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, precision)
}

function ScheduleDate({ value }) {
  return value ? <Timestamp at={value} /> : '—'
}

function scheduleCadence(hours) {
  if (!hours) return '—'
  if (hours % 24 === 0) return hours === 24 ? 'Daily' : `Every ${hours / 24} days`
  return hours === 1 ? 'Hourly' : `Every ${hours} hours`
}

export function ScheduleSummary({ schedule, project, showOwner = true, showTicket = true, showNextRun = true }) {
  const { owner_name: owner, cadence_hours: cadence, state, next_at: next } = schedule
  const recurringTicket = schedule.reusable_ticket
  const formerTicket = schedule.former_ticket
  return (
    <dl className="schedule-summary">
      {showOwner && <div><dt>Owner</dt><dd>{owner || 'Unavailable assignee'}</dd></div>}
      {project && <div><dt>Project</dt><dd>{project}</dd></div>}
      <div><dt>Cadence</dt><dd>{scheduleCadence(cadence)}</dd></div>
      <div><dt>Status</dt><dd>{scheduleStates[state]}</dd></div>
      {showNextRun && state === 'active' && <div><dt>Next run</dt><dd><ScheduleDate value={next} /></dd></div>}
      {showTicket && recurringTicket && <div><dt>Recurring ticket</dt><dd><TaskLink id={recurringTicket.id} reference={recurringTicket.key} /></dd></div>}
      {showTicket && formerTicket && <div><dt>Former recurring ticket</dt><dd><TaskLink id={formerTicket.id} reference={formerTicket.key} /></dd></div>}
      {(recurringTicket || formerTicket) && (
        <div><dt>Last reviewed</dt><dd>{schedule.last_reviewed_at
          ? <ScheduleDate value={schedule.last_reviewed_at} /> : 'Not yet reviewed'}</dd></div>
      )}
    </dl>
  )
}

export function OccurrenceHistory({ occurrences }) {
  if (!occurrences?.length) return <p className="schedule-muted">No runs recorded yet.</p>
  return (
    <details className="schedule-history">
      <summary>Recent runs · {occurrences.length}</summary>
      <ul>
        {occurrences.map(run => (
          <li key={run.due_at}>
            <ScheduleDate value={run.due_at} />
            <span>{runStates[run.status]}</span>
            {run.task_id != null ? (
              <BoardLink href={taskHref(run.task_id, run.task_key)}>{taskLabel(run.task_id, run.task_key)}</BoardLink>
            ) : <span className="schedule-muted">No ticket issued</span>}
          </li>
        ))}
      </ul>
    </details>
  )
}

export function useScheduleSave(path, onChanged, method = 'POST') {
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  async function save(body) {
    setPending(true)
    setError('')
    try {
      const result = await request(path, { body, method })
      onChanged(result)
    } catch (failure) {
      setError(failure.message)
    } finally {
      setPending(false)
    }
  }
  return { pending, error, save }
}

function RecurringControls({ schedule, onChanged }) {
  const { pending, error, save } = useScheduleSave(`/schedules/${encodeURIComponent(schedule.id)}/state`, onChanged)
  const [next, setNext] = useState('')
  const [confirmCancel, setConfirmCancel] = useState(false)
  if (schedule.state === 'canceled') return null
  return (
    <div className="schedule-actions" data-reload-blocked={pending || Boolean(next) || confirmCancel}>
      {schedule.state === 'active' ? (
        <button type="button" disabled={pending} onClick={() => save({ change: 'pause' })}>Pause</button>
      ) : (
        <form onSubmit={event => {
          event.preventDefault()
          save({ change: 'resume', next_at: new Date(next).toISOString() })
        }}>
          <label>Resume at (device time)
            <input type="datetime-local" value={next} disabled={pending} required onChange={event => setNext(event.target.value)} />
          </label>
          <button type="submit" disabled={pending}>Resume</button>
        </form>
      )}
      {confirmCancel ? (
        <div className="schedule-actions">
          <button type="button" disabled={pending} onClick={() => save({ change: 'cancel' })}>Confirm cancellation</button>
          <button type="button" disabled={pending} onClick={() => setConfirmCancel(false)}>Keep schedule</button>
        </div>
      ) : <button type="button" disabled={pending} onClick={() => setConfirmCancel(true)}>Cancel schedule</button>}
      {error && <p role="alert">{error}</p>}
    </div>
  )
}

function MaintenanceControls({ project, schedule, owners, onChanged }) {
  const initialNext = asDeviceDate(schedule.next_at)
  const initialMembers = schedule.members || []
  const [owner, setOwner] = useState(schedule.owner)
  const [hours, setHours] = useState(String(schedule.cadence_hours))
  const [next, setNext] = useState(initialNext)
  const [state, setState] = useState(schedule.state)
  const [members, setMembers] = useState(initialMembers)
  const { pending, error, save } = useScheduleSave('/schedules/maintenance', onChanged)
  const available = new Map(owners.map(option => [option.id, option.name]))
  for (const id of [schedule.owner, ...initialMembers]) {
    if (!available.has(id)) available.set(id, 'Unavailable assignee')
  }
  const membersChanged = members.length !== initialMembers.length || members.some(id => !initialMembers.includes(id))
  const changes = {}
  if (owner !== schedule.owner) changes.owner = owner
  if (hours !== String(schedule.cadence_hours)) changes.cadence_hours = Number(hours)
  if (next !== initialNext && next) changes.next_at = new Date(next).toISOString()
  if (state !== schedule.state) changes.state = state
  if (membersChanged) changes.members = members
  const dirty = Object.keys(changes).length > 0
  return (
    <details className="schedule-editor">
      <summary>Edit maintenance schedule</summary>
      <form onSubmit={event => {
        event.preventDefault()
        if (dirty) save({ project, ...changes })
      }} data-reload-blocked={pending || dirty}>
        <fieldset disabled={pending}>
          <label>Owner
            <select value={owner} onChange={event => setOwner(event.target.value)}>
              {[...available].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
          </label>
          <label>Cadence in hours
            <input type="number" min="1" step="1" required value={hours} onChange={event => setHours(event.target.value)} />
          </label>
          <label>Next run (device time)
            <input type="datetime-local" required value={next} onChange={event => setNext(event.target.value)} />
          </label>
          <label>Status
            <select value={state} onChange={event => setState(event.target.value)}>
              <option value="active">Active</option>
              <option value="paused">Paused</option>
            </select>
          </label>
          <label>Expected owners (optional)
            <select multiple value={members} size={Math.min(Math.max(available.size, 2), 6)}
              onChange={event => setMembers(Array.from(event.target.selectedOptions, option => option.value))}>
              {[...available].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
          </label>
        </fieldset>
        <button type="submit" disabled={pending || !dirty}>Save schedule</button>
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  )
}

function ScheduleControls({ project, schedule, ownerChoices, onChanged }) {
  if (!ownerChoices) return <RecurringControls key={schedule.state} schedule={schedule} onChanged={onChanged} />
  return (
    <MaintenanceControls
      key={JSON.stringify([schedule.id, schedule.owner, schedule.cadence_hours, schedule.next_at,
        schedule.state, schedule.members])}
      project={project} schedule={schedule} owners={ownerChoices} onChanged={onChanged} />
  )
}

function ScheduleLink({ schedule, project, allProjects }) {
  return <BoardLink href={scheduleDetailHref(schedule, project, allProjects)} data-schedule-id={schedule.ticket ? taskHref(schedule.ticket) : schedule.id}>
    {schedule.ticket && <><span className="ticket-id">{schedule.ticket}</span>{' '}</>}
    <MarkdownInline text={schedule.title} links={false} />
  </BoardLink>
}

function scheduleOwner(schedule) {
  return {
    id: schedule.owner,
    name: schedule.owner_name || 'Unavailable assignee',
    profile: schedule.owner_profile,
  }
}

export function GoalReviewCadence({ schedule, reviewTime, showState = true }) {
  const time = schedule?.review_time ?? reviewTime
  const interval = schedule?.cadence === 'interval'
  const zone = !schedule?.time_zone || schedule.time_zone === 'America/Los_Angeles' ? 'Pacific' : schedule.time_zone
  if (!interval && !time) return 'No schedule set'
  return <>
    {interval ? longInterval(schedule.cadence_hours) : <><time dateTime={time}>{time}</time> {zone} daily</>}
    {showState && schedule?.state === 'paused' && ' · Paused'}
    {showState && schedule?.state === 'canceled' && ' · Canceled'}
  </>
}

function longInterval(hours) {
  return hours === 1 ? 'Every hour' : `Every ${hours} hours`
}

export function GoalReviewTime({ goal, onChanged }) {
  const schedule = goal.review_schedule
  const savedMode = schedule?.cadence === 'interval' ? 'interval' : 'daily'
  const savedTime = schedule?.review_time ?? goal.review_time ?? ''
  const savedHours = String(schedule?.cadence_hours ?? '')
  const savedAnchor = asDeviceDate(schedule?.anchor_at, 19)
  const paused = schedule?.state === 'paused'
  const [draft, setDraft] = useState({})
  const { mode = savedMode, time = savedTime, hours = savedHours, anchor = savedAnchor } = draft
  const dirty = mode !== savedMode || (mode === 'daily' ? time !== savedTime : hours !== savedHours || anchor !== savedAnchor)
  const ready = mode === 'daily' ? Boolean(time) : Number.isSafeInteger(Number(hours)) && Number(hours) > 0 && Boolean(anchor)
  const { pending, error, save } = useScheduleSave(
    `/tasks/${encodeURIComponent(goal.ticket)}/recurrence`, () => { setDraft({}); onChanged() },
  )
  return (
    <details className="schedule-editor">
      <summary>Edit review schedule</summary>
      <form className="schedule-review-form" onSubmit={event => {
        event.preventDefault()
        if (!ready || !dirty) return
        const settings = mode === 'daily' ? { review_time: time }
          : { cadence_hours: Number(hours), next_at: new Date(anchor).toISOString() }
        save({ change: 'enable', ...settings })
      }} data-reload-blocked={pending || dirty}>
        <label>Cadence
          <select value={mode} disabled={pending} onChange={event => {
            const value = event.currentTarget.value
            setDraft(current => ({ ...current, mode: value }))
          }}>
            <option value="daily">Daily at a Pacific time</option>
            <option value="interval">Fixed interval</option>
          </select>
        </label>
        {mode === 'daily' ? <label>Daily review time (Pacific)
          <input type="time" value={time} required disabled={pending} onChange={event => {
            const value = event.currentTarget.value
            setDraft(current => ({ ...current, time: value }))
          }} />
        </label> : <>
          <label>Interval in hours
            <input type="number" min="1" step="1" value={hours} required disabled={pending}
              onChange={event => {
            const value = event.currentTarget.value
            setDraft(current => ({ ...current, hours: value }))
          }} />
          </label>
          <label>First review (device time)
            <input type="datetime-local" step="1" value={anchor} required disabled={pending}
              onChange={event => {
            const value = event.currentTarget.value
            setDraft(current => ({ ...current, anchor: value }))
          }} />
          </label>
        </>}
        <div className="schedule-actions">
          <button type="submit" disabled={pending || !ready || !dirty}>Save review schedule</button>
          {(schedule || savedTime) && <>
            <button type="button" disabled={pending}
              onClick={() => save({ change: paused ? 'resume' : 'pause' })}>{paused ? 'Resume' : 'Pause'}</button>
            <button type="button" disabled={pending} onClick={() => save({ change: 'cancel' })}>Cancel schedule</button>
          </>}
        </div>
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  )
}

function ScheduleRowIdentity({ schedule, projectName, state, children }) {
  const owner = scheduleOwner(schedule)
  return <div className="goal-list-meta">
    {state && <strong>{scheduleStates[state]}</strong>}
    <InlineProfile name={owner.name} avatarUrl={owner.profile?.avatar_url} showAvatar={Boolean(owner.id)} />
    <span>{projectName}</span>
    {children}
  </div>
}

function GoalScheduleRow({ goal, project, projects, onChanged }) {
  const title = <BoardLink href={goalTicketHref(goal.ticket, project)}>
    <span className="ticket-id">{goal.ticket}</span> <MarkdownInline text={goal.title} links={false} />
  </BoardLink>
  return (
    <OverviewListRow title={title}>
      <div className="goal-list-meta schedule-timing">
        {goal.review_schedule?.next_at && <strong>Next review <ScheduleDate value={goal.review_schedule.next_at} /></strong>}
        <span>Review schedule <GoalReviewCadence schedule={goal.review_schedule} reviewTime={goal.review_time} showState={false} /></span>
      </div>
      <ScheduleRowIdentity schedule={goal} projectName={projectTitle(projects, goal.project)} state={goal.review_schedule?.state}>
        {goal.recent_reviews?.[0]?.at && <span>Last reviewed <ScheduleDate value={goal.recent_reviews[0].at} /></span>}
        {goal.deadline && <span>Deadline <time dateTime={goal.deadline}>{goal.deadline}</time></span>}
      </ScheduleRowIdentity>
      <ScheduleDescription value={goal.description} />
      {goal.editable === true && <GoalReviewTime goal={goal} onChanged={onChanged} />}
    </OverviewListRow>
  )
}

function ScheduleDescription({ value }) {
  return value && <p className="schedule-description"><MarkdownInline text={value} links={false} /></p>
}

function RecentScheduleActivity({ schedules, goals, project, allProjects }) {
  const rows = schedules.flatMap(schedule => (schedule.recent_occurrences || [])
    .filter(run => run.status !== 'pending' && runStates[run.status])
    .map(run => ({
      key: `${schedule.id}:${run.due_at}`,
      dueAt: run.due_at,
      at: run.due_at || run.completed_at || run.deadline_at,
      title: schedule.title,
      outcome: runStates[run.status],
      owner: scheduleOwner(schedule),
      actor: run.actor,
      actorProfile: run.actor_profile,
      href: run.task_id != null ? taskHref(run.task_id, run.task_key)
        : scheduleDetailHref(schedule, schedule.project || project, allProjects),
    })))
  for (const goal of goals) {
    for (const review of goal.recent_reviews || []) {
      rows.push({
        key: `review:${review.event_id}`,
        dueAt: review.due_at,
        at: review.due_at || review.at,
        title: goal.title,
        outcome: review.note || 'Review completed',
        owner: scheduleOwner(goal),
        actor: review.actor,
        actorProfile: review.actor_profile,
        href: review.url,
      })
    }
  }
  const recent = rows.filter(row => row.at).sort((left, right) => Date.parse(right.at) - Date.parse(left.at))
  return (
    <section className="feed-section schedule-overview-activity" aria-labelledby="schedule-activity-title">
      <h2 id="schedule-activity-title">Recent activity</h2>
      {recent.length ? <ol className="goal-activity-list" role="list">
        {recent.map(row => <li key={row.key} className="goal-activity-row">
          <h3><BoardLink href={row.href}><MarkdownInline text={row.title} links={false} /></BoardLink></h3>
          <div className="goal-list-meta">
            <span>{row.dueAt ? 'Triggered' : 'Recorded'} <ScheduleDate value={row.at} /></span>
            {row.actor && <InlineProfile name={profileName(row.actor, row.actorProfile)} avatarUrl={row.actorProfile?.avatar_url} />}
            {row.owner.id !== row.actor && <span>
              Schedule owner <InlineProfile name={row.owner.name} avatarUrl={row.owner.profile?.avatar_url} />
            </span>}
          </div>
          <p className="schedule-activity-outcome"><MarkdownInline text={row.outcome} links={false} /></p>
        </li>)}
      </ol> : <p className="report-note">No recent schedule activity.</p>}
    </section>
  )
}

function CompleteScheduleReview({ schedule, onChanged }) {
  const [note, setNote] = useState('')
  const { pending, error, save } = useScheduleSave(
    `/schedules/${encodeURIComponent(schedule.id)}/complete-review`, () => { setNote(''); onChanged() },
  )
  return (
    <details className="schedule-editor">
      <summary>Complete review</summary>
      <form className="schedule-review-form" onSubmit={event => {
        event.preventDefault()
        save({ note: note.trim(), review_ready_event_id: schedule.review_ready_event_id })
      }} data-reload-blocked={pending || Boolean(note)}>
        <label>Review outcome
          <textarea rows="3" required value={note} disabled={pending} onChange={event => setNote(event.target.value)} />
        </label>
        <button type="submit" disabled={pending || !note.trim()}>Record outcome and park ticket</button>
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  )
}

function latestRecurringActivity(occurrences = []) {
  return occurrences.reduce((latest, run) => {
    const triggered = run.task_id != null ? run.due_at : null
    const at = run.completed_at || (run.status === 'missed' ? run.deadline_at : triggered)
    return at && (!latest || Date.parse(at) > Date.parse(latest)) ? at : latest
  }, null)
}

function RecurringScheduleRow({ row, project, projects, allProjects, maintenance, onChanged }) {
  const { schedule, kind } = row
  const managed = kind === 'maintenance'
  const showHistory = managed || !schedule.reusable_ticket
  const editable = !allProjects && (managed ? maintenance.editable : showHistory && schedule.editable === true)
  const scheduleProject = schedule.project || project
  const title = <ScheduleLink schedule={schedule} project={scheduleProject} allProjects={allProjects} />
  const lastActivity = schedule.last_reviewed_at ? null : latestRecurringActivity(schedule.recent_occurrences)
  return (
    <OverviewListRow title={title}>
      <div className="goal-list-meta schedule-timing">
        {schedule.state === 'active' && <strong>Next run <ScheduleDate value={schedule.next_at} /></strong>}
        <span>Cadence {scheduleCadence(schedule.cadence_hours)}</span>
      </div>
      <ScheduleRowIdentity schedule={schedule} projectName={projectTitle(projects, scheduleProject)} state={schedule.state}>
        {managed && schedule.reusable_ticket && <span>
          Recurring ticket <TaskLink id={schedule.reusable_ticket.id} reference={schedule.reusable_ticket.key} />
        </span>}
        {schedule.last_reviewed_at && <span>Last reviewed <ScheduleDate value={schedule.last_reviewed_at} /></span>}
        {lastActivity && <span>Last activity <ScheduleDate value={lastActivity} /></span>}
      </ScheduleRowIdentity>
      <ScheduleDescription value={schedule.step} />
      {showHistory && <OccurrenceHistory occurrences={schedule.recent_occurrences} />}
      {editable && <ScheduleControls project={scheduleProject} schedule={schedule}
        ownerChoices={managed ? maintenance.owner_choices : undefined} onChanged={onChanged} />}
    </OverviewListRow>
  )
}

export function ScheduleContents({ data, project, projects, allProjects, onChanged, list, returning, rememberSchedule }) {
  const { recurring, goal_reviews: goalReviews = [], maintenance, project_maintenance: projectMaintenance } = data
  const schedule = maintenance.schedule
  const [showCanceled, setShowCanceled] = useState(returning?.showCanceled ?? false)
  const hasCanceled = recurring.some(item => item.state === 'canceled')
  const visibleRecurring = showCanceled ? recurring : recurring.filter(item => item.state !== 'canceled')
  const visibleMaintenance = allProjects ? projectMaintenance || [] : schedule ? [schedule] : []
  const rows = [
    ...goalReviews.map(schedule => ({ kind: 'goal', schedule })),
    ...visibleRecurring.map(schedule => ({ kind: 'recurring', schedule })),
    ...visibleMaintenance.map(schedule => ({ kind: 'maintenance', schedule })),
  ]
  rows.sort((left, right) => scheduleOwner(left.schedule).name.localeCompare(scheduleOwner(right.schedule).name))
  function rememberClickedSchedule(event) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    const link = event.target.closest('a[data-schedule-id]')
    if (link) rememberSchedule?.(link, showCanceled)
  }
  return (
    <ReportsLayout contentClassName="schedule-overview-list" contentRef={list} onContentClickCapture={rememberClickedSchedule}
      sidebar={<RecentScheduleActivity schedules={[...visibleRecurring, ...visibleMaintenance]} goals={goalReviews}
        project={project} allProjects={allProjects} />}>
      {hasCanceled && <label className="schedule-canceled-filter">
        <input type="checkbox" checked={showCanceled} onChange={event => setShowCanceled(event.target.checked)} />
        Show canceled
      </label>}
      {hasCanceled && !visibleRecurring.length && <p>All recurring schedules are canceled. Select Show canceled to see them.</p>}
      {!rows.length && <p>{allProjects
        ? 'No schedules in your accessible projects.' : 'No schedules in this project.'}</p>}
      {rows.length > 0 && <ol className="goal-activity-list" role="list">
        {rows.map(row => row.kind === 'goal'
          ? <GoalScheduleRow key={row.schedule.ticket} goal={row.schedule}
            project={allProjects ? undefined : project} projects={projects} onChanged={onChanged} />
          : <RecurringScheduleRow key={row.schedule.id} row={row} project={project} projects={projects}
            allProjects={allProjects} maintenance={maintenance} onChanged={onChanged} />)}
      </ol>}
      {!allProjects && !maintenance.editable && <p className="schedule-muted">
        Only the project manager can view and edit the maintenance schedule.
      </p>}
      {!allProjects && maintenance.editable && !schedule && <p className="schedule-muted">
        This project has no maintenance schedule.
      </p>}
    </ReportsLayout>
  )
}

function ScheduleDetail({ data, projects, onChanged }) {
  const { kind, project, runs, schedule, editable, owner_choices: ownerChoices } = data
  return (
    <>
      <section className="panel schedule-panel" aria-label="Schedule details">
        <ScheduleSummary schedule={schedule} project={projectTitle(projects, project)} />
        {schedule.can_complete_review === true && <CompleteScheduleReview
          key={schedule.review_ready_event_id} schedule={schedule} onChanged={onChanged} />}
        {editable === true && <ScheduleControls project={project} schedule={schedule}
          ownerChoices={kind === 'maintenance' ? ownerChoices : undefined} onChanged={onChanged} />}
      </section>
      <section className="panel schedule-panel" aria-labelledby="schedule-runs">
        <h2 id="schedule-runs">Recent runs</h2>
        <RecurringRunList runs={runs} showOutcome />
      </section>
    </>
  )
}

export default function Schedules({
  id, ticket, project, projects, requestedProject, revision, onChanged, allProjects, scheduleReturn,
}) {
  const navigate = useBoardNavigation()
  const selected = ticket ? taskHref(ticket) : id
  const detailPath = ticket ? `/tasks/${encodeURIComponent(ticket)}/recurrence` : `/schedules/${id}`
  const path = selected ? queryPath(detailPath, { project: requestedProject })
    : queryPath('/schedules', { view: 'team', ...(allProjects ? { scope: 'all' } : { project }) })
  const resource = useResource(path, revision)
  const listProject = requestedProject || resource.data?.project || project
  const schedule = resource.data?.schedule
  const detailTitle = schedule?.title
  const heading = detailTitle && schedule.ticket ? `${schedule.ticket} · ${detailTitle}` : detailTitle || 'Schedules'
  const canonicalHref = id && !resource.pending && !resource.error && schedule?.ticket
    ? scheduleDetailHref(schedule, listProject, allProjects) : null
  useEffect(() => {
    if (canonicalHref) navigate?.(canonicalHref, { replace: true, reveal: false, preserveHash: true })
  }, [canonicalHref, navigate])
  useContentTitle(selected && detailTitle ? heading : null)
  const label = selected ? 'schedule' : 'schedules'
  const list = useRef(null)
  const title = useRef(null)
  const previous = scheduleReturn?.current
  const returning = !selected && previous?.path === path ? previous : null
  function rememberSchedule(link, showCanceled) {
    if (scheduleReturn) scheduleReturn.current = {
      id: link.dataset.scheduleId, path, href: schedulesHref(project, allProjects),
      offset: link.getBoundingClientRect().top, showCanceled,
    }
  }
  useLayoutEffect(() => {
    if (!previous || selected === previous.id) return
    if (!returning) {
      scheduleReturn.current = null
      return
    }
    if (resource.pending) return
    const frame = window.requestAnimationFrame(() => {
      scheduleReturn.current = null
      const link = [...(list.current?.querySelectorAll('a[data-schedule-id]') || [])]
        .find(link => link.dataset.scheduleId === returning.id)
      if (!link) {
        title.current?.focus()
        return
      }
      link.focus({ preventScroll: true })
      window.scrollBy(0, link.getBoundingClientRect().top - returning.offset)
    })
    return () => window.cancelAnimationFrame(frame)
  }, [selected, previous, returning, resource.pending, scheduleReturn])
  const backHref = previous && previous.id === selected ? previous.href : schedulesHref(listProject, allProjects)
  return (
    <section className="reports" aria-labelledby={ticket ? `task-${ticket}` : id ? `schedule-${id}` : 'schedules'}>
      <div className="page-heading schedule-heading">
        <h1 id={ticket ? `task-${ticket}` : id ? `schedule-${id}` : 'schedules'} ref={title} tabIndex={selected ? undefined : -1}>{heading}</h1>
        {selected ? <BackLink href={backHref}>Back to Schedules</BackLink>
          : <BackLink href={'#' + new URLSearchParams(allProjects ? { scope: 'all' } : { project })}>Back to Tasks</BackLink>}
      </div>
      {selected && resource.error?.status === 404 ? <p className="section-message" role="status">Schedule unavailable.</p>
        : <ResourceStatus resource={resource} label={label} />}
      {resource.data && (selected ? <ScheduleDetail data={resource.data} projects={projects} onChanged={onChanged} />
        : <ScheduleContents key={path} data={resource.data} project={project} projects={projects} allProjects={allProjects}
          onChanged={onChanged} list={list} returning={returning} rememberSchedule={rememberSchedule} />)}
    </section>
  )
}
