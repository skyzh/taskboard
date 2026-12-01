import React, { useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { BoardLink, useContentTitle } from './BoardNavigation.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import GoalActivityEvidence from './GoalActivity.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { goalsHref, projectFilters } from './projectScope.js'
import { asDeviceDate, useScheduleSave } from './Schedules.jsx'
import { useReportDay } from './ReportTime.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import { AssigneeAvatar, EvidenceLinks, GoalAssessmentDetails, LoadMore, ResourceStatus, Status, TaskLink, Timestamp, eventHref, profileName, taskHref } from './shared.jsx'
import { markdownHref } from './sourceLinks.js'
import { useTimeZone } from './timeZone.js'
import { DependencyGraph } from './WaitDependencies.jsx'

const goalStates = { open: 'Open', completed: 'Completed', stopped: 'Stopped' }
const goalStateOrder = Object.keys(goalStates)
const goalFilters = [{ value: 'all', label: 'All' }, ...goalStateOrder.map(value => ({ value, label: goalStates[value] }))]
const scheduleStates = { active: 'Active', paused: 'Paused', canceled: 'Canceled' }
const scheduleActions = { advance: 'Advance', review: 'Review' }

function sortedGoals(items, filter) {
  const activity = goal => {
    const time = Date.parse(goal.last_activity_at)
    return Number.isNaN(time) ? -Infinity : time
  }
  return items.filter(goal => filter === 'all' || goal.state === filter)
    .sort((left, right) => activity(right) - activity(left))
}

function ownerName(owner, profile) {
  if (!owner) return 'Unassigned'
  return typeof owner === 'string' ? profileName(owner, profile) : profileName(owner.id, owner)
}

function GoalPerson({ person, profile }) {
  const name = ownerName(person, profile)
  return <span className="goal-person">
    {person && <AssigneeAvatar name={name} url={profile?.avatar_url ?? person.avatar_url} inline />}
    <span>{name}</span>
  </span>
}

function GoalState({ goal, projectName }) {
  return <p className="event-meta">
    <strong>{goalStates[goal.state]}</strong>
    <GoalPerson person={goal.owner} profile={goal.owner_profile} />
    {projectName && <span>{projectName}</span>}
    {goal.deadline && <span>Deadline <time dateTime={goal.deadline}>{goal.deadline}</time> Pacific</span>}
    {goal.deadline_missed && <strong>Deadline missed</strong>}
  </p>
}

function OriginalGoalContext({ goal, projectName }) {
  return <p className="event-meta">
    <GoalPerson person={goal.owner} profile={goal.profile} />
    <span>{projectName}</span>
    <span>{goal.kind === 'standing' ? 'Standing goal' : 'Dated goal'}</span>
    {goal.deadline && <span>Deadline <time dateTime={goal.deadline}>{goal.deadline}</time> Pacific</span>}
  </p>
}

function GoalScheduleEditor({ path, schedule, onChanged }) {
  const [cadence, setCadence] = useState(schedule?.cadence || 'daily')
  const [dirty, setDirty] = useState(false)
  const { pending, error, save } = useScheduleSave(path, () => {
    setDirty(false)
    onChanged()
  }, schedule ? 'PATCH' : 'POST')

  function submit(event) {
    event.preventDefault()
    if (pending) return
    const values = new FormData(event.currentTarget)
    const stop = values.get('stop_after')
    const prompt = values.get('prompt')?.trim()
    save({
      action: values.get('action'), state: values.get('state'), cadence,
      time_zone: values.get('time_zone').trim(),
      ...(cadence === 'daily' ? { local_time: values.get('local_time') } : {
        cadence_hours: Number(values.get('cadence_hours')),
        anchor_at: new Date(values.get('anchor_at')).toISOString(),
      }),
      ...(stop && { stop_after: new Date(stop).toISOString() }),
      ...(prompt && { prompt }),
    })
  }

  return <details className="schedule-editor">
    <summary>{schedule ? 'Edit schedule' : 'Add schedule'}</summary>
    <form className="schedule-review-form" onSubmit={submit}
      onChange={() => setDirty(true)} data-reload-blocked={pending || dirty}>
      <label>Action
        <select name="action" defaultValue={schedule?.action || 'advance'} disabled={pending}>
          <option value="advance">Advance</option>
          <option value="review">Review</option>
        </select>
      </label>
      <label>Status
        <select name="state" defaultValue={schedule?.state || 'active'} disabled={pending}>
          {Object.entries(scheduleStates).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label>Cadence
        <select value={cadence} onChange={event => setCadence(event.target.value)} disabled={pending}>
          <option value="daily">Daily</option>
          <option value="interval">Fixed interval</option>
        </select>
      </label>
      <label>Time zone
        <input name="time_zone" defaultValue={schedule?.time_zone || 'America/Los_Angeles'} required disabled={pending} />
      </label>
      {cadence === 'daily' ? <label>Daily time
        <input name="local_time" type="time" defaultValue={schedule?.local_time} required disabled={pending} />
      </label> : <>
        <label>Interval in hours
          <input name="cadence_hours" type="number" min="1" step="1" defaultValue={schedule?.cadence_hours}
            required disabled={pending} />
        </label>
        <label>First run (device time)
          <input name="anchor_at" type="datetime-local" step="1" defaultValue={asDeviceDate(schedule?.anchor_at, 19)}
            required disabled={pending} />
        </label>
      </>}
      <label>Stop after (device time)
        <input name="stop_after" type="datetime-local" step="1" defaultValue={asDeviceDate(schedule?.stop_after, 19)} disabled={pending} />
      </label>
      <label>Prompt
        <textarea name="prompt" rows={3} defaultValue={schedule?.prompt} disabled={pending} />
      </label>
      <div className="schedule-actions">
        <button type="submit" disabled={pending || !dirty}>{pending ? 'Saving…' : 'Save schedule'}</button>
      </div>
      {error && <p role="alert">{error}</p>}
    </form>
  </details>
}

export function GoalSchedules({ goal, path, onChanged }) {
  return <section className="goal-section schedule-panel" aria-label="Goal schedules">
    <h2>Schedules</h2>
    {!goal.schedules?.length && <p className="schedule-muted">No schedules yet.</p>}
    <ul className="event-list" role="list">
      {goal.schedules?.map(schedule => <li key={schedule.schedule_id} className="schedule-item">
        <h3>{scheduleActions[schedule.action]} · {scheduleStates[schedule.state]}</h3>
        <dl className="schedule-summary">
          <div><dt>Cadence</dt><dd>{schedule.cadence === 'daily'
            ? <>Daily at <time dateTime={schedule.local_time}>{schedule.local_time}</time> {schedule.time_zone}</>
            : <>Every {schedule.cadence_hours} {schedule.cadence_hours === 1 ? 'hour' : 'hours'}</>}</dd></div>
          {schedule.anchor_at && <div><dt>First run</dt><dd><Timestamp at={schedule.anchor_at} /></dd></div>}
          {schedule.next_at && <div><dt>Next run</dt><dd><Timestamp at={schedule.next_at} /></dd></div>}
          {schedule.stop_after && <div><dt>Stop after</dt><dd><Timestamp at={schedule.stop_after} /></dd></div>}
        </dl>
        {schedule.prompt && <Markdown text={schedule.prompt} />}
        {schedule.legacy_ticket
          ? <BoardLink href={taskHref(schedule.legacy_ticket)}>Review schedule on {schedule.legacy_ticket}</BoardLink>
          : goal.can_edit && <GoalScheduleEditor schedule={schedule}
            path={path + '/schedules/' + encodeURIComponent(schedule.schedule_id)} onChanged={onChanged} />}
      </li>)}
    </ul>
    {goal.can_edit && <GoalScheduleEditor key={goal.schedules?.length || 0} path={path + '/schedules'} onChanged={onChanged} />}
  </section>
}

const runEvidence = [['Delivered', 'delivered'], ['Started', 'started'], ['Completed', 'completed'], ['Missed', 'missed']]

function GoalEvidence({ evidence, linkLabel }) {
  const source = evidence.event_id ? eventHref(evidence.event_id) : markdownHref(evidence.url)
  return <div className="goal-evidence">
    {(evidence.at || evidence.actor || source) && <p className="event-meta">
      {evidence.at && <Timestamp at={evidence.at} />}
      {evidence.actor && <GoalPerson person={evidence.actor} profile={evidence.actor_profile} />}
      {source && <BoardLink href={source}>{linkLabel}</BoardLink>}
    </p>}
    {evidence.note && <Markdown text={evidence.note} />}
    {evidence.details && evidence.details !== evidence.note && <Markdown text={evidence.details} />}
    <GoalAssessmentDetails assessment={evidence.assessment} />
    <EvidenceLinks links={evidence.links} />
  </div>
}

function GoalDecisionForm({ decision, path, runKey, onChanged }) {
  const [choice, setChoice] = useState('')
  const { pending, error, save } = useScheduleSave(path + '/runs/final-decision', onChanged)
  return <form className="ownership-form decision-form"
    data-reload-blocked={pending || Boolean(choice)} onSubmit={event => {
      event.preventDefault()
      if (choice && !pending) save({ key: runKey, request_id: decision.requested_event_id, choice })
    }}>
    <fieldset disabled={pending}>
      <legend>Choose Continue or Stop</legend>
      {decision.choices.map(option => <label key={option}>
        <input type="radio" name="final-goal-decision" value={option} checked={choice === option}
          onChange={() => setChoice(option)} required />
        <span>{option}</span>
      </label>)}
    </fieldset>
    {error && <p role="alert">{error}</p>}
    <button type="submit" disabled={pending || !choice}>{pending ? 'Recording…' : 'Record decision'}</button>
  </form>
}

function FinalReportDecision({ decision, path, runKey, onChanged }) {
  if (!decision?.requested_event_id || !decision.ticket) return null
  if (decision.choices?.length) return <div>
    <p>
      <BoardLink href={eventHref(decision.report_event_id)}>Read final report</BoardLink>
      {decision.answered_event_id
        ? <> · <BoardLink href={eventHref(decision.answered_event_id)}>Recorded answer · {decision.choice}</BoardLink></>
        : decision.state === 'open' && !decision.can_answer && ' · Awaiting a decision'}
    </p>
    {decision.can_answer && <GoalDecisionForm key={decision.requested_event_id}
      decision={decision} path={path} runKey={runKey} onChanged={onChanged} />}
  </div>
  const href = taskHref(decision.ticket) + '?' + new URLSearchParams({ 'decision-request': decision.requested_event_id })
  return <p>
    <BoardLink href={href}>{decision.state === 'open' ? 'Choose Continue or Stop' : 'Open final report decision'}</BoardLink>
    {decision.answered_event_id && <> · <BoardLink href={eventHref(decision.answered_event_id)}>Recorded answer</BoardLink></>}
  </p>
}

function GoalRunTiming({ run, includeDue = false, omitCompletion = false }) {
  const fields = runEvidence.filter(([, field]) => run[field + '_at'] && !(omitCompletion && field === 'completed'))
  if (!fields.length && !(includeDue && run.due_at)) return null
  return <dl className="schedule-summary">
    {includeDue && run.due_at && <div><dt>Due</dt><dd><Timestamp at={run.due_at} /></dd></div>}
    {fields.map(([label, field]) => {
      const at = run[field + '_at']
      const event = run[field + '_event_id']
      return <div key={field}><dt>{label}</dt><dd>{event
        ? <BoardLink href={eventHref(event)}><Timestamp at={at} /></BoardLink>
        : <Timestamp at={at} />}</dd></div>
    })}
  </dl>
}

const advanceDate = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' })
const advanceDay = new Intl.DateTimeFormat('en-US', { month: 'numeric', day: 'numeric', timeZone: 'UTC' })

function AdvanceWeek({ runs, finished }) {
  const today = useReportDay()
  const { formatDay } = useTimeZone()
  const counts = new Map()
  let latest = ''
  for (const run of runs) {
    if (run.action !== 'advance') continue
    const at = run.started_at || run.completed_at || run.missed_at || run.delivered_at
    if (!at) continue
    const day = formatDay(at)
    if (day > latest) latest = day
    if (run.started_at || run.completed_at) counts.set(day, (counts.get(day) || 0) + 1)
  }
  if (!latest) return null
  const end = new Date(finished || latest > today ? latest : today)
  return <ol className="outcome-week goal-advance-week" role="list" aria-label="Advance runs by day">
    {Array.from({ length: 7 }, (_, index) => {
      const date = new Date(end)
      date.setUTCDate(end.getUTCDate() - (6 - index))
      const day = date.toISOString().slice(0, 10)
      const count = counts.get(day) || 0
      return <li key={day} data-ran={count > 0} aria-label={`${advanceDate.format(date)}, ${count} Advance ${count === 1 ? 'run' : 'runs'}`}>
        <time dateTime={day}>{advanceDay.format(date)}</time>
        <strong>{count || '–'}</strong>
      </li>
    })}
  </ol>
}

function GoalRuns({ runs, path, onChanged, advanceOnly, finished }) {
  if (!runs.length) return null
  return <section className="goal-section schedule-panel" aria-label="Goal run history">
    <h2>{advanceOnly ? 'Advance run history' : 'Run history'}</h2>
    <AdvanceWeek runs={runs} finished={finished} />
    <details className="goal-run-details">
      <summary>Run details</summary>
      <ol className="event-list" role="list">
        {runs.map(run => <li className="event-row" key={run.key}>
          <h3>{scheduleActions[run.action]}{run.due_at && <> due <Timestamp at={run.due_at} /></>}</h3>
          <GoalRunTiming run={run} />
          <FinalReportDecision decision={run.final_report_decision} path={path} runKey={run.key} onChanged={onChanged} />
        </li>)}
      </ol>
    </details>
  </section>
}

const reviewStates = { pending: 'Pending', missed: 'Missed', completed: 'Completed' }

function GoalReviews({ reviews, path, revision, onChanged, runs }) {
  const page = useLoadedPages(path + '/reviews', {}, revision, { firstPage: reviews })
  const decisions = new Map(runs.map(run => [run.key, run.final_report_decision]))
  const available = ![401, 403, 404].includes(page.error?.status)
  const items = available ? page.data?.items : null
  return <section className="goal-section schedule-panel" aria-label="Goal review history">
    <h2>Reviews</h2>
    <ResourceStatus resource={page} label="goal reviews" />
    {items?.length ? <ol className="event-list" role="list">
      {items.map(review => <li className="event-row goal-review" key={review.key}>
        <h3>{review.key.startsWith('final-review:') ? 'Final Review' : 'Review'} · {reviewStates[review.state]}</h3>
        <GoalRunTiming run={review} includeDue omitCompletion={Boolean(review.result?.at && review.result.event_id)} />
        {review.result ? <GoalEvidence evidence={review.result} linkLabel="Review activity" />
          : review.state === 'completed' && <p className="schedule-muted">No signed result is available.</p>}
        <FinalReportDecision decision={review.final_report_decision ?? decisions.get(review.key)}
          path={path} runKey={review.key} onChanged={onChanged} />
      </li>)}
    </ol> : items && <p className="schedule-muted">No Reviews recorded yet.</p>}
    {available && <LoadMore page={page} label="reviews" />}
  </section>
}

function WorkPrerequisite({ dependency }) {
  const { kind, target, wait, source } = dependency
  let prerequisite
  if (kind === 'question') {
    prerequisite = <>Waiting for <BoardLink href={target.url}>a decision{target.owner?.name && ` from ${target.owner.name}`}</BoardLink></>
  } else if (kind === 'timed') {
    prerequisite = <>Waiting until <Timestamp at={target.at} /></>
  } else if (target) {
    prerequisite = <>Waiting for <TaskLink reference={target.key} title={target.title} />
      {target.step && <> · Step {target.step.position}. {target.step.label}</>}
      {' '}<Status state={target.state} />
      {dependency.needs_verification && <> · Verify prerequisite</>}
    </>
  } else {
    prerequisite = kind === 'unavailable' ? 'Prerequisite unavailable' : 'No verified prerequisite'
  }
  return <p className="event-meta">
    <span>{prerequisite}</span>
    <BoardLink href={eventHref(wait.event_id)} aria-label={`Wait activity for ${source.key}`}>Wait activity</BoardLink>
  </p>
}

function LinkedWorkDetails({ work }) {
  if (!Object.hasOwn(work, 'brief') && !Object.hasOwn(work, 'outcome')) return null
  return <details className="goal-linked-details">
    <summary>Details for {work.ticket}</summary>
    <div>
      <h3>Ticket description</h3>
      {work.brief ? <Markdown text={work.brief} /> : <p className="schedule-muted">No description is available.</p>}
      <h3>Latest signed outcome</h3>
      {work.outcome ? <GoalEvidence evidence={work.outcome} linkLabel="Outcome activity" />
        : <p className="schedule-muted">No signed outcome is available.</p>}
    </div>
  </details>
}

function GoalDetail({ goal, projectName, path, revision, onChanged, activity, evidence }) {
  useContentTitle(goal.title)
  const dependencies = new Map(goal.linked_work_dependencies?.map(item => [item.source.key, item]))
  const finalReport = goal.outcome?.report
  const showMissingOutcome = goal.state !== 'open' || Object.hasOwn(goal, 'outcome')
  const runs = goal.runs || []
  const otherRuns = goal.reviews ? runs.filter(run => run.action !== 'review') : runs
  const nextRun = goal.schedules?.filter(schedule => schedule.state === 'active' && schedule.next_at)
    .sort((left, right) => Date.parse(left.next_at) - Date.parse(right.next_at))[0]
  return <div className="goal-detail">
    <section className="goal-section schedule-panel" aria-label="Goal outcome">
      <h1 id="reports"><MarkdownInline text={goal.title} links={false} /></h1>
      <GoalState goal={goal} projectName={projectName} />
      {goal.description && <div className="goal-description"><Markdown text={goal.description} /></div>}
      {nextRun && <p className="goal-next-run">Next {scheduleActions[nextRun.action]} <Timestamp at={nextRun.next_at} /></p>}
      {goal.outcome ? <section className="goal-final-outcome">
        <h2>Final outcome</h2>
        <GoalEvidence evidence={goal.outcome} linkLabel="Final outcome activity" />
        {finalReport && finalReport.event_id !== goal.outcome.event_id && <section className="goal-final-report">
          <h3>Final Review report</h3>
          <GoalEvidence evidence={finalReport} linkLabel="Final Review activity" />
        </section>}
      </section> : showMissingOutcome && <p className="schedule-muted">
        {goal.state === 'open' ? 'No final outcome yet.' : 'No signed final outcome is available.'}
      </p>}
      {goal.completion_check && <section><h2>Completion check</h2><Markdown text={goal.completion_check} /></section>}
      <GoalExploration legacyTicket={goal.legacy_ticket} idleAdvance={goal.idle_advance} />
      {goal.legacy_ticket && <p><BoardLink href={taskHref(goal.legacy_ticket)}>Original goal ticket · {goal.legacy_ticket}</BoardLink></p>}
    </section>
    <ResourceStatus resource={activity} label="goal activity" />
    {evidence && <GoalActivityEvidence goal={evidence} />}
    {goal.reviews && <GoalReviews reviews={goal.reviews} path={path} revision={revision} onChanged={onChanged} runs={runs} />}
    {Boolean(goal.linked_work?.length) && <section className="goal-section schedule-panel" aria-label="Linked work">
      <h2>Linked work</h2>
      <DependencyGraph items={goal.linked_work_dependencies || []} contributors={goal.linked_work.map(work => ({
        key: work.ticket, title: work.title, state: work.state, url: taskHref(work.ticket),
      }))} />
      <ul className="event-list" role="list">
        {goal.linked_work.map(work => <li key={work.ticket} className="event-row">
          <p><TaskLink reference={work.ticket} title={work.title} /></p>
          <p className="event-meta"><GoalPerson person={work.owner} profile={work.owner_profile} /><Status state={work.state} /></p>
          {dependencies.has(work.ticket) && <WorkPrerequisite dependency={dependencies.get(work.ticket)} />}
          <LinkedWorkDetails work={work} />
        </li>)}
      </ul>
    </section>}
    {(Boolean(goal.schedules?.length) || goal.can_edit) && <GoalSchedules goal={goal} path={path} onChanged={onChanged} />}
    <GoalRuns runs={otherRuns} path={path} onChanged={onChanged} advanceOnly={Boolean(goal.reviews)} finished={goal.state !== 'open'} />
  </div>
}

function GoalExploration({ legacyTicket, idleAdvance }) {
  if (!idleAdvance || (!legacyTicket && !idleAdvance.enabled)) return null
  return <section aria-label={legacyTicket ? 'Exploration' : 'Idle Advance'}>
    <h2>{legacyTicket ? 'Exploration' : 'Advance when idle'}</h2>
    {legacyTicket && <p>{idleAdvance.enabled ? 'Keep exploring' : 'One Explore pass per day'}</p>}
    {legacyTicket && idleAdvance.criterion && <h3>Stop condition</h3>}
    {idleAdvance.criterion && <Markdown text={idleAdvance.criterion} />}
  </section>
}

export default function Goals({ project, projects, goalId, legacy, agent, from, revision, onFilter }) {
  const [filter, setFilter] = useState('all')
  const selected = goalId || legacy
  const summaryScope = projectFilters(project)
  const watching = from === 'watching' && Boolean(agent)
  const list = useResource(!goalId ? queryPath('/goals', { project }) : null, revision)
  const goals = list.data?.items || []
  const matchingLegacy = legacy && goals.find(goal => goal.legacy_ticket === legacy && (!agent || goal.owner === agent))
  const id = goalId || matchingLegacy?.goal_id
  const path = id ? '/goals/' + encodeURIComponent(id) : null
  const page = useResource(path, revision)
  const detail = page.data?.goal || page.data
  const activityKey = detail?.legacy_ticket || legacy
  const legacyFallback = legacy && list.data && !matchingLegacy
  const readScopedActivity = !selected || watching || legacyFallback
  const activity = useResource(readScopedActivity || detail?.legacy_ticket ? queryPath('/reports/goal-activity',
    readScopedActivity ? { ...summaryScope, owner: from ? agent : undefined, watching: watching || undefined }
      : { project: detail.project },
  ) : null, revision)
  const activityItems = activity.data?.items || []
  const evidence = activityKey && activityItems.find(item => item.key === activityKey && (!agent || item.owner === agent))
  const visible = !watching || Boolean(evidence)
  const watchedKeys = watching ? new Set(activityItems.map(item => item.key)) : null
  const mappedKeys = new Set(goals.map(goal => goal.legacy_ticket))
  const originals = activityItems.filter(goal => !mappedKeys.has(goal.key))
  const owners = [...new Map(goals.filter(goal => goal.owner)
    .map(goal => [goal.owner, ownerName(goal.owner, goal.owner_profile)])
    .concat(originals.map(goal => [goal.owner, ownerName(goal.owner, goal.profile)])))]
    .sort((left, right) => left[1].localeCompare(right[1]))
  const items = sortedGoals(goals.filter(goal => (!agent || goal.owner === agent) && (!watchedKeys || watchedKeys.has(goal.legacy_ticket))), filter)
  const originalItems = filter === 'all' ? originals.filter(goal => !agent || goal.owner === agent) : []
  const projectNames = new Map(projects?.map(({ prefix, title }) => [prefix, title]))
  const projectName = prefix => projectNames.get(prefix) || (prefix === 'T' ? 'Taskboard' : null)
  const unavailable = ((legacyFallback || watching) && activity.data && selected && !evidence)
    || (agent && detail && detail.owner !== agent)
  const showsDetail = detail && visible && !unavailable
  return <section className="reports goal-activity" aria-label="Goals">
    {selected ? <BoardLink className="back-link" href={goalsHref(project, null, { agent, from })}>Back to Goals</BoardLink>
      : from && <BoardLink className="back-link" href={`#reports?${new URLSearchParams({ ...summaryScope, view: from })}`}>Back to Reports</BoardLink>}
    {!showsDetail && <h1 id="reports">Goals</h1>}
    <ResourceStatus resource={list} label="goals" />
    <ResourceStatus resource={page} label="goal" />
    {!showsDetail && <ResourceStatus resource={activity} label="goal activity" />}
    {unavailable && <p className="section-message" role="status">This goal is unavailable in the selected view.</p>}
    {showsDetail && <GoalDetail goal={detail} projectName={projectName(detail.project)} path={path}
      revision={revision} onChanged={page.retry} activity={activity} evidence={evidence} />}
    {legacyFallback && evidence && <div className="goal-detail">
      <section className="goal-section schedule-panel" aria-label="Original goal">
        <h2><TaskLink reference={evidence.key} title={evidence.summary} /></h2>
        <OriginalGoalContext goal={evidence} projectName={projectName(evidence.project)} />
      </section>
      <GoalActivityEvidence goal={evidence} />
    </div>}
    {!selected && list.data && (!watching || activity.data) && <>
      <SegmentedControl className="goal-state-filter" label="Goal status" value={filter} options={goalFilters} onChange={setFilter} />
      {!from && owners.length > 0 && <div className="goal-activity-filters">
        <label>Owner<span className="embedded-picker">
          <select aria-label="Owner" value={agent || ''}
            onChange={event => onFilter(goalsHref(project, null, { agent: event.target.value }))}>
            <option value="">All owners</option>
            {owners.map(([owner, name]) => <option key={owner} value={owner}>{name}</option>)}
          </select>
          <ChevronDown size={14} aria-hidden="true" focusable="false" />
        </span></label>
      </div>}
      {items.length > 0 || originalItems.length > 0 ? <ul className="goal-activity-list" role="list" aria-label="Goal outcomes">
        {items.map(goal => <li className="goal-activity-row" key={goal.goal_id}>
          <h2><BoardLink href={goalsHref(project, goal.goal_id, { agent, from })}><MarkdownInline text={goal.title} links={false} /></BoardLink></h2>
          <GoalState goal={goal} projectName={projectName(goal.project)} />
          {goal.last_activity_at && <p className="goal-list-activity">Last activity <Timestamp at={goal.last_activity_at} /></p>}
        </li>)}
        {originalItems.map(goal => <li className="goal-activity-row" key={goal.key}>
          <h2><BoardLink href={goalsHref(project, null, { agent, from, legacy: goal.key })}>{goal.summary}</BoardLink></h2>
          <OriginalGoalContext goal={goal} projectName={projectName(goal.project)} />
          {goal.last_completed_at && <p className="goal-list-activity">Last completed check <Timestamp at={goal.last_completed_at} /></p>}
        </li>)}
      </ul> : !activity.pending && <p className="section-message" role="status">
        {filter === 'all' ? 'No goals in the selected projects.' : `No ${goalStates[filter].toLowerCase()} goals in the selected projects.`}
      </p>}
    </>}
  </section>
}
