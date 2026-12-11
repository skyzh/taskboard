import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { ChevronDown, CircleDot, Compass, FileCheck } from 'lucide-react'
import { BackLink, BoardLink, useBoardLocation, useBoardNavigation, useContentTitle } from './BoardNavigation.jsx'
import { queryPath, request, useLoadedPages, useResource } from './data.js'
import DateCountStrip from './DateCountStrip.jsx'
import EditToggle from './EditToggle.jsx'
import { goalReviewOnlyAdvisory } from './DriGoal.jsx'
import GoalActivityEvidence from './GoalActivity.jsx'
import GoalRow, { GoalEvidenceDate } from './GoalRow.jsx'
import { decisionsHref } from './InboxReceiptActions.jsx'
import TicketDetailNavigation, { TicketDetailHeading, showPendingTicketNavigation, ticketDetailHref } from './TicketDetailNavigation.jsx'
import { WatchDeliveryButtons, ticketWatchMode } from './TicketWatchControl.jsx'
import InlineMedia from './InlineMedia.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { goalsHref, goalTicketHref, projectFilters, projectTitle } from './projectScope.js'
import { searchHref, ticketSearchOrigin } from './searchRoutes.js'
import { asDeviceDate, useScheduleSave } from './Schedules.jsx'
import ReportGoalHealth from './ReportGoalHealth.jsx'
import { manualRelationshipRows, RecordGraph, RecordRelationships, recordGraphHref } from './RecordGraph.jsx'
import OverviewListRow from './OverviewListRow.jsx'
import ReportsLayout from './ReportsLayout.jsx'
import { ReportTime, useReportDay } from './ReportTime.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'
import { EvidenceLinks, GoalAssessmentDetails, InlineProfile, LoadMore, ResourceStatus, Status, TaskLink, Timestamp, eventHref, profileName, taskHref } from './shared.jsx'
import { markdownHref } from './sourceLinks.js'
import { OwnershipOwnerPicker, useOwnershipOptions } from './TaskOwnership.jsx'
import { useTimeZone } from './timeZone.js'
import { DependencyGraph } from './WaitDependencies.jsx'

const goalStates = { open: 'Open', completed: 'Completed', stopped: 'Stopped' }
const goalStateOrder = Object.keys(goalStates)
const goalFilters = [...goalStateOrder.map(value => ({ value, label: goalStates[value] })), { value: 'all', label: 'All' }]
const goalSortOptions = [
  ['', 'Recent activity'],
  ['deadline', 'Deadline'],
  ['owner', 'Owner'],
  ['created', 'Created date'],
  ['health', 'Goal health'],
]
function matchesGoalEvent(eventId, requested) {
  return Boolean(requested && String(eventId) === requested)
}

function reviewMatchesEvent(review, requested) {
  return matchesGoalEvent(review.result?.event_id ?? review.completed_event_id, requested)
}
const goalHealthOrder = { pending_done: 0, overdue: 1, at_risk: 2, on_track: 3, unassessed: 4 }
const goalOrder = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

function sortDate(value, newestFirst = false) {
  const timestamp = Date.parse(value)
  if (!Number.isFinite(timestamp)) return null
  return newestFirst ? -timestamp : timestamp
}

function sortValue(goal, order) {
  switch (order) {
    case 'deadline': return sortDate(goal.deadline)
    case 'owner': return goal.owner ? ownerName(goal.owner, goal.owner_profile || goal.profile) : null
    case 'created': return sortDate(goal.created_at, true)
    case 'health': return goalHealthOrder[goal.health_status] ?? null
    default: return sortDate(goal.last_activity_at || goal.last_completed_at, true)
  }
}

function compareGoalValues(left, right) {
  if (left == null) return right == null ? 0 : 1
  if (right == null) return -1
  return typeof left === 'string' ? goalOrder.compare(left, right) : left - right
}
const scheduleStates = { active: 'Active', paused: 'Paused', canceled: 'Canceled' }
const scheduleActions = { advance: 'Advance', review: 'Review' }
const goalScheduleModes = { review: 'Review only', advance: 'Advance and Review' }
const idleWithCondition = 'idle_with_condition'
const advanceModes = {
  with_review: 'With scheduled Review',
  daily: 'At a daily local time',
  interval: 'At an hourly interval',
  idle: 'Keep exploring when idle',
  [idleWithCondition]: 'Keep exploring when idle with a stop condition',
}

function advanceChoice(setup) {
  return setup?.advance_mode === 'idle' && setup.stopping_criterion ? idleWithCondition : setup?.advance_mode ?? ''
}

function ownerName(owner, profile) {
  if (!owner) return 'Unassigned'
  return typeof owner === 'string' ? profileName(owner, profile) : profileName(owner.id, owner)
}

function GoalPerson({ person, profile }) {
  return <InlineProfile name={ownerName(person, profile)} avatarUrl={profile?.avatar_url ?? person?.avatar_url}
    showAvatar={Boolean(person)} />
}

function GoalState({ goal, projectName, showMissedStatus = true }) {
  return <p className="event-meta">
    <strong>{goalStates[goal.state]}</strong>
    <GoalPerson person={goal.owner} profile={goal.owner_profile} />
    {projectName && <span>{projectName}</span>}
    {goal.deadline && <span>Deadline <time dateTime={goal.deadline}>{goal.deadline}</time> Pacific</span>}
    {showMissedStatus && goal.deadline_missed && <strong>Deadline missed</strong>}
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

function GoalScheduleEditor({ path, schedule, timeZone, onChanged }) {
  const [cadence, setCadence] = useState(schedule?.cadence || 'daily')
  const [dirty, setDirty] = useState(false)
  const { pending, error, save } = useScheduleSave(path, result => {
    setDirty(false)
    onChanged(result)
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
        <input name="time_zone" defaultValue={schedule?.time_zone || timeZone || 'America/Los_Angeles'} required disabled={pending} />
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

function workSetupFields(setup, draft) {
  const advance = setup.advance_schedule
  const reviewZone = setup.review?.time_zone ?? 'America/Los_Angeles'
  const mode = advanceChoice(setup)
  return {
    scheduleType: mode ? 'advance' : 'review',
    mode,
    criterion: setup.stopping_criterion ?? '',
    reviewTime: setup.review?.local_time ?? '',
    reviewZone,
    advanceTime: advance?.local_time ?? '',
    advanceZone: advance?.time_zone ?? reviewZone,
    cadenceHours: advance?.cadence_hours ?? '',
    anchorAt: asDeviceDate(advance?.anchor_at, 19) ?? '',
    ...draft,
  }
}

function selectedAdvanceMode(fields) {
  return fields.scheduleType === 'advance' ? fields.mode || 'with_review' : null
}

function GoalWorkSetupEditor({ setup, path, onChanged, canSetStopCondition }) {
  const [draft, setDraft] = useState({})
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(null)
  const fields = workSetupFields(saved?.previous === setup ? saved.setup : setup, draft)
  const advanceMode = selectedAdvanceMode(fields)
  const dirty = Object.keys(draft).length > 0

  function field(name) {
    return {
      value: fields[name],
      onChange: event => {
        const value = event.target.value
        setDraft(previous => ({ ...previous, [name]: value }))
      },
    }
  }

  async function submit(event) {
    event.preventDefault()
    if (pending || !dirty) return
    setPending(true)
    try {
      const current = await request(path, { cache: 'no-store' })
      if (!current.can_edit_work_setup) throw new Error('This Goal schedule can no longer be edited.')
      const next = workSetupFields(current.work_setup, draft)
      const choice = selectedAdvanceMode(next)
      const mode = choice === idleWithCondition ? 'idle' : choice
      const criterion = choice === idleWithCondition ? next.criterion.trim() : null
      if (choice === idleWithCondition && !criterion) throw new Error('Write a stop condition for idle Advance.')
      const review = { local_time: next.reviewTime, time_zone: next.reviewZone.trim() }
      const advance = mode === 'daily' ? { local_time: next.advanceTime, time_zone: next.advanceZone.trim() }
        : mode === 'interval' ? { cadence_hours: Number(next.cadenceHours), anchor_at: new Date(next.anchorAt).toISOString() }
          : null
      const result = await request(path + '/work-setup', { method: 'PUT', body: {
        advance_mode: mode, review,
        ...(advance && { advance_schedule: advance }),
        ...(mode === 'idle' && { stopping_criterion: criterion }),
      } })
      setSaved({ previous: setup, setup: result.goal.work_setup })
      setDraft({})
      setError('')
      onChanged(result)
    } catch (failure) {
      setError(failure.message)
    } finally {
      setPending(false)
    }
  }

  return <details className="schedule-editor">
    <summary>Edit Goal schedule</summary>
    <form className="schedule-review-form" onSubmit={submit} data-reload-blocked={pending || dirty}>
      <label>Goal schedule
        <select {...field('scheduleType')} disabled={pending}>
          {Object.entries(goalScheduleModes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      {fields.scheduleType === 'review' && <p className="schedule-muted">
        The Goal owner reviews. For a shared outcome, assign linked tickets to contributors.
      </p>}
      <label>Review time
        <input name="review_time" type="time" {...field('reviewTime')} required disabled={pending} />
      </label>
      <label>Review time zone
        <input name="review_zone" {...field('reviewZone')} required disabled={pending} />
      </label>
      {advanceMode && <label>Advance cadence
        <select {...field('mode')} value={advanceMode} disabled={pending}>
          {Object.entries(advanceModes).filter(([value]) => value !== idleWithCondition || canSetStopCondition)
            .map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>}
      {advanceMode === idleWithCondition && <label>Keep exploring until
        <input name="stopping_criterion" {...field('criterion')} maxLength={500} required disabled={pending} />
      </label>}
      {advanceMode === 'daily' && <>
        <label>Daily Advance time
          <input name="advance_time" type="time" {...field('advanceTime')} required disabled={pending} />
        </label>
        <label>Advance time zone
          <input name="advance_zone" {...field('advanceZone')} required disabled={pending} />
        </label>
      </>}
      {advanceMode === 'interval' && <>
        <label>Interval in hours
          <input name="cadence_hours" type="number" min="1" step="1" {...field('cadenceHours')} required disabled={pending} />
        </label>
        <label>First Advance (device time)
          <input name="anchor_at" type="datetime-local" step="1" {...field('anchorAt')} required disabled={pending} />
        </label>
      </>}
      <div className="schedule-actions">
        <button type="submit" disabled={pending || !dirty}>{pending ? 'Saving…' : 'Save Goal schedule'}</button>
      </div>
      {error && <p role="alert">{error}</p>}
    </form>
  </details>
}

export function GoalSchedules({ goal, path, onChanged, signedIn }) {
  const [lastSave, setLastSave] = useState(null)
  const schedules = goal.schedules || []
  const setup = goal.work_setup
  const visibleSchedules = schedules.filter(schedule =>
    setup?.advance_owner !== 'others' || setup.advance_mode || schedule.action !== 'advance' || schedule.state !== 'paused')
  const workSetupPath = goal.goal_id === goal.legacy_ticket && goal.legacy_ticket
    ? '/tasks/' + encodeURIComponent(goal.legacy_ticket) + '/goal' : path
  const idle = goal.idle_advance?.enabled
  const savedAdvance = setup ? advanceChoice(setup)
    : idle ? (goal.idle_advance.criterion ? idleWithCondition : 'idle') : null
  const stoppingCriterion = savedAdvance === idleWithCondition
    ? (setup ? setup.stopping_criterion : goal.idle_advance.criterion) : null
  const scheduledAdvance = visibleSchedules.some(schedule => schedule.action === 'advance' &&
    (schedule.state === 'active' || !setup && schedule.state === 'paused'))
  const scheduleType = savedAdvance || scheduledAdvance ? 'advance' : 'review'

  function changed(result) {
    setLastSave({ path, advisory: goalReviewOnlyAdvisory(result) })
    onChanged()
  }

  return <section className="goal-section schedule-panel" aria-label="Goal schedules">
    <h2>Schedules</h2>
    {lastSave?.path === path && lastSave.advisory && <p className="schedule-muted" role="status">{lastSave.advisory}</p>}
    {(setup || idle || schedules.some(schedule => schedule.state !== 'canceled')) && <dl className="schedule-summary">
      <div><dt>Saved schedule</dt><dd>{goalScheduleModes[scheduleType]}</dd></div>
      {savedAdvance && <div><dt>Advance cadence</dt><dd>{advanceModes[savedAdvance]}</dd></div>}
      {stoppingCriterion && <div className="goal-stop-condition">
        <dt>Keep exploring until</dt>
        <dd>{setup ? <MarkdownInline text={stoppingCriterion} /> : <Markdown text={stoppingCriterion} />}</dd>
      </div>}
    </dl>}
    {setup && goal.can_edit_work_setup &&
      <GoalWorkSetupEditor key={workSetupPath} setup={setup} path={workSetupPath} onChanged={changed}
        canSetStopCondition={Boolean(goal.legacy_ticket || setup.stopping_criterion)} />}
    {!schedules.length && !idle && !setup && <p className="schedule-muted">No schedules yet.</p>}
    {goal.can_edit && <>
      <p className="schedule-muted">Add a schedule for each extra daily Review or Advance time, or for a fixed interval.</p>
      <GoalScheduleEditor key={path + ':' + schedules.length} path={path + '/schedules'}
        timeZone={setup?.review?.time_zone} onChanged={changed} />
    </>}
    {visibleSchedules.length > 0 && <ul className="event-list" role="list">
      {visibleSchedules.map(schedule => {
        const next = schedule.state === 'active' && schedule.next_at
        const since = schedule.anchor_at && <div className="schedule-muted">Since <Timestamp at={schedule.anchor_at} /></div>
        return <li key={schedule.schedule_id} className="schedule-item">
          <h3>{scheduleActions[schedule.action]} · {schedule.superseded ? 'Superseded' : scheduleStates[schedule.state]}</h3>
          <dl className="schedule-summary">
            <div><dt>Cadence</dt><dd>{schedule.cadence === 'daily'
              ? <>Daily at <time dateTime={schedule.local_time}>{schedule.local_time}</time>
                  {schedule.time_zone && ` ${schedule.time_zone === 'America/Los_Angeles' ? 'PT' : schedule.time_zone}`}</>
              : <>Every {schedule.cadence_hours} {schedule.cadence_hours === 1 ? 'hour' : 'hours'}</>}
              {!next && since}</dd></div>
            {next && <div><dt>Next run</dt><dd><Timestamp at={next} />{since}</dd></div>}
            {schedule.stop_after && <div><dt>Stop after</dt><dd><Timestamp at={schedule.stop_after} /></dd></div>}
          </dl>
          {schedule.prompt && <Markdown text={schedule.prompt} />}
          {schedule.legacy_ticket
            ? signedIn && <BoardLink href={taskHref(schedule.legacy_ticket)}>Review schedule on {schedule.legacy_ticket}</BoardLink>
            : goal.can_edit && <GoalScheduleEditor schedule={schedule}
              path={path + '/schedules/' + encodeURIComponent(schedule.schedule_id)} onChanged={changed} />}
        </li>
      })}
    </ul>}
  </section>
}

const runEvidence = [
  ['App accepted', 'app_accepted'], ['Delivered', 'delivered'],
  ['Started', 'started'], ['Completed', 'completed'], ['Missed', 'missed'],
]

function GoalEvidence({ evidence, linkLabel }) {
  const source = evidence.event_id ? eventHref(evidence.event_id) : markdownHref(evidence.url)
  return <div className="goal-evidence">
    {(evidence.at || evidence.actor || source) && <p className="event-meta">
      {evidence.at && <ReportTime at={evidence.at} />}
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
        ? <BoardLink href={eventHref(event)}><ReportTime at={at} linked /></BoardLink>
        : <ReportTime at={at} />}</dd></div>
    })}
  </dl>
}

function GoalRunWeek({ runs, finished }) {
  const today = useReportDay()
  const { formatDay } = useTimeZone()
  const counts = new Map()
  let latest = ''
  for (const run of runs) {
    const advancesGoal = run.action === 'advance' || run.includes_advance
    const activity = advancesGoal ? run.started_at || run.completed_at : run.completed_at
    const at = activity || run.missed_at || run.delivered_at
    if (!at) continue
    const day = formatDay(at)
    if (day > latest) latest = day
    if (activity) counts.set(day, (counts.get(day) || 0) + 1)
  }
  if (!latest) return null
  const end = new Date(finished || latest > today ? latest : today)
  const days = Array.from({ length: 7 }, (_, index) => {
    const date = new Date(end)
    date.setUTCDate(end.getUTCDate() - (6 - index))
    const day = date.toISOString().slice(0, 10)
    return { day, count: counts.get(day) || 0 }
  })
  return <DateCountStrip days={days} label="Review and Advance runs by day" countName="goal run" />
}

export function GoalRuns({ runs, path, onChanged, hasReviewHistory, finished, targetRun, activityAnchor }) {
  return <section className="goal-section schedule-panel" aria-label="Goal run history">
    <h2>Run history</h2>
    <GoalRunWeek runs={runs} finished={finished} />
    <details className="goal-run-details" open={targetRun ? true : undefined}>
      <summary>Run details</summary>
      <ol className="event-list" role="list">
        {runs.map(run => <li className="event-row" key={run.key}
          id={run === targetRun ? activityAnchor : undefined} tabIndex={run === targetRun ? -1 : undefined}>
          <h3>{run.includes_advance ? 'Advance with Review' : scheduleActions[run.action]}
            {run.due_at && <> due <Timestamp at={run.due_at} /></>}</h3>
          <GoalRunTiming run={run} />
          {(!hasReviewHistory || run.action !== 'review') &&
            <FinalReportDecision decision={run.final_report_decision} path={path} runKey={run.key} onChanged={onChanged} />}
        </li>)}
      </ol>
    </details>
  </section>
}

const reviewStates = { pending: 'Pending', missed: 'Missed', completed: 'Completed' }

function GoalReviewReceipts({ review }) {
  const hasDeliveryTiming = review.due_at || runEvidence.some(([, field]) => field !== 'completed' && review[field + '_at'])
  return hasDeliveryTiming ? <details className="goal-run-details">
    <summary>Review timing</summary>
    <GoalRunTiming run={review} includeDue omitCompletion />
  </details> : null
}

function GoalReviews({ reviews, path, mutationPath, revision, onChanged, runs, linkedReview, activityAnchor }) {
  const page = useLoadedPages(path + '/reviews', {}, revision, { firstPage: reviews })
  const decisions = new Map(runs.map(run => [run.key, run.final_report_decision]))
  const available = ![401, 403, 404].includes(page.error?.status)
  let items = available ? page.data?.items : null
  if (available && linkedReview) {
    items = [...(items || [])]
    const matchingIndex = items.findIndex(review => review.key === linkedReview.key)
    if (matchingIndex === -1) items.unshift(linkedReview)
    else items[matchingIndex] = linkedReview
  }
  return <section className="goal-section schedule-panel" aria-label="Goal review history">
    <h2>Reviews</h2>
    <ResourceStatus resource={page} label="goal reviews" />
    {items?.length ? <ol className="event-list" role="list">
      {items.map(review => <li className="event-row goal-review" key={review.key}
        id={review.key === linkedReview?.key ? activityAnchor : undefined}
        tabIndex={review.key === linkedReview?.key ? -1 : undefined}>
        <h3>{review.key.startsWith('final-review:') ? 'Final Review' : 'Review'} · {reviewStates[review.state]}</h3>
        {review.state === 'completed'
          ? !review.result?.at && <GoalRunTiming run={{ completed_at: review.completed_at, completed_event_id: review.completed_event_id }} />
          : <GoalRunTiming run={review} includeDue omitCompletion={Boolean(review.result?.at && review.result.event_id)} />}
        {review.result ? <GoalEvidence evidence={review.result} linkLabel="Review activity" />
          : review.state === 'completed' && <p className="schedule-muted">No signed result is available.</p>}
        {review.state === 'completed' && <GoalReviewReceipts review={review} />}
        <FinalReportDecision decision={review.final_report_decision ?? decisions.get(review.key)}
          path={mutationPath} runKey={review.key} onChanged={onChanged} />
      </li>)}
    </ol> : items && <p className="schedule-muted">No reviews recorded yet.</p>}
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
  } else if (kind === 'external') {
    prerequisite = <>Waiting for {target?.name || 'an external condition'}
      {dependency.needs_verification && <> · Verify prerequisite</>}
    </>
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

function LinkedWorkDetails({ work, dependency }) {
  const signedDetails = Object.hasOwn(work, 'brief') || Object.hasOwn(work, 'outcome')
  const status = <>
    <p className="event-meta"><GoalPerson person={work.owner} profile={work.owner_profile} /><Status state={work.state} /></p>
    {dependency && <WorkPrerequisite dependency={dependency} />}
  </>
  if (!signedDetails) return status
  return <details className="goal-linked-details">
    <summary>Details for {work.ticket}</summary>
    <div>
      {status}
      <h3>Ticket description</h3>
      {work.brief ? <Markdown text={work.brief} /> : <p className="schedule-muted">No description is available.</p>}
      <h3>Latest signed outcome</h3>
      {work.outcome ? <GoalEvidence evidence={work.outcome} linkLabel="Outcome activity" />
        : <p className="schedule-muted">No signed outcome is available.</p>}
    </div>
  </details>
}

function GoalOwnership({ goal, path, revision, refreshing, open, onChanged, onTransferred }) {
  const advisoryId = useId()
  const [draft, setDraft] = useState(null)
  const mutation = useTransitionRequest(() => {
    setDraft(null)
    onTransferred()
  }, 'Goal owner updated.', error => {
    if (error.status === 409) onChanged()
  })
  const currentOwner = typeof goal.owner === 'string' ? goal.owner : goal.owner?.id
  const options = useOwnershipOptions(open, goal.project, revision, currentOwner)
  const { owner = '', note = '', expectedOwner } = draft || {}
  const stale = Boolean(draft && expectedOwner !== currentOwner)
  const busy = mutation.blocked || (refreshing && mutation.feedback && !mutation.feedback.error)
  const canSave = !busy && !stale && note.trim() && options.people.some(person => person.id === owner)

  function update(values) {
    setDraft(previous => ({ expectedOwner: currentOwner, ...previous, ...values }))
    mutation.clear()
  }

  function submit(event) {
    event.preventDefault()
    if (!canSave) return
    return mutation.submit(`${path}/ownership`, { owner, expected_owner: expectedOwner, note: note.trim() })
  }

  return <div className="task-ownership" hidden={!open}>
    <form className="ownership-form" onSubmit={submit} data-reload-blocked={Boolean(mutation.blocked || owner || note)}>
      <h2>Transfer Goal ownership</h2>
      <p>Current owner <GoalPerson person={goal.owner} profile={goal.owner_profile} /></p>
      {goal.owner_transfer_advisory && <p id={advisoryId} role="note">{goal.owner_transfer_advisory}</p>}
      {stale && <>
        <p role="status">The Goal owner changed. Review the current owner before transferring.</p>
        <button type="button" onClick={() => {
          setDraft({ expectedOwner: currentOwner, note })
          mutation.clear()
        }}>Choose a new owner</button>
      </>}
      <OwnershipOwnerPicker options={options} owner={owner} onOwnerChange={value => update({ owner: value })}
        disabled={busy || stale} />
      <label>Reason for the transfer
        <textarea value={note} rows={3} required disabled={busy || stale}
          onChange={event => update({ note: event.target.value })} />
      </label>
      <button type="submit" disabled={!canSave} aria-describedby={goal.owner_transfer_advisory ? advisoryId : undefined}>
        {mutation.saving ? 'Transferring…' : 'Transfer ownership'}
      </button>
      {(!stale || !mutation.feedback?.pendingRequest) && <TransitionFeedback mutation={mutation} />}
    </form>
  </div>
}

function GoalDetail({ goal, projectName, path, revision, refreshing, onChanged, onTransferred, activity, evidence,
  signedIn, backLink, activityEvent, graph, graphHref, detailHref }) {
  useContentTitle(goal.title)
  const [ownershipOpen, setOwnershipOpen] = useState(false)
  const mutationPath = '/goals/' + encodeURIComponent(goal.goal_id)
  const dependencies = new Map(goal.linked_work_dependencies?.map(item => [item.source.key, item]))
  const finalReport = goal.outcome?.report
  const showMissingOutcome = goal.state !== 'open' || Object.hasOwn(goal, 'outcome')
  const runs = goal.runs || []
  const targetRun = runs.find(run => (!goal.reviews || run.action !== 'review')
    && matchesGoalEvent(run.completed_event_id, activityEvent))
  const targetOutcome = matchesGoalEvent(goal.outcome?.event_id, activityEvent)
  // The exact signed read preserves the difference between a blank result and a deleted receipt.
  const reviewPath = signedIn && activityEvent && goal.reviews && !targetRun && !targetOutcome
    ? queryPath(path + '/reviews', { event_id: activityEvent }) : null
  const reviewLookup = useResource(reviewPath, revision)
  const linkedReview = reviewLookup.data?.items?.find(review => reviewMatchesEvent(review, activityEvent))
  const activityAnchor = activityEvent ? 'goal-event-' + activityEvent : undefined
  const missingActivity = Boolean(activityAnchor && !targetRun && !targetOutcome && !linkedReview && !reviewLookup.pending)
  const showSchedules = Boolean(goal.schedules?.length || goal.idle_advance?.enabled || goal.work_setup || goal.can_edit)
  const nextRun = goal.schedules?.filter(schedule => schedule.state === 'active' && schedule.next_at)
    .sort((left, right) => Date.parse(left.next_at) - Date.parse(right.next_at))[0]
  const title = <MarkdownInline text={goal.title} links={false} />
  const watchPath = signedIn && goal.ticket ? `/goals/${encodeURIComponent(goal.ticket)}/watch` : null
  const canTransfer = signedIn && goal.can_transfer_owner
  const canEditRelationships = signedIn && (goal.can_add_relationships || goal.relationships?.some(row => row.can_edit))
  const canEdit = canTransfer || canEditRelationships
  const actions = (watchPath || canEdit) && <div className="ticket-heading-actions">
    {watchPath && <WatchDeliveryButtons key={watchPath} path={watchPath} reference={`Goal ${goal.ticket}`}
      mode={ticketWatchMode(goal)} pending={refreshing} onChanged={() => onChanged()} />}
    {canEdit && <EditToggle label="Edit Goal" active={ownershipOpen}
      onToggle={() => setOwnershipOpen(open => !open)} />}
  </div>
  const work = (goal.linked_work || []).map(item => ({
    key: item.ticket, title: item.title, state: item.state, url: taskHref(item.ticket),
  }))
  const linkedWork = (goal.linked_work || []).map((item, index) => ({
    label: 'Linked work', reverseLabel: 'Contributes to', node: work[index],
    details: <LinkedWorkDetails work={item} dependency={dependencies.get(item.ticket)} />,
  }))
  const relationships = [...manualRelationshipRows(goal), ...linkedWork]
  const workDependencies = dependencies.size > 0 && <details>
    <summary>Linked work dependencies</summary>
    <DependencyGraph items={goal.linked_work_dependencies} contributors={work} />
  </details>
  const body = graph ? <>
    {!goal.ticket && <h1 id="reports">{title}</h1>}
    <RecordGraph focal={{ key: goal.ticket || goal.goal_id, title: goal.title, url: detailHref, type: 'goal' }}
      relationships={relationships}>{workDependencies}</RecordGraph>
  </> : <div className="goal-detail">
    <div className="goal-detail-primary">
      <section className="goal-section schedule-panel" aria-label="Goal outcome"
        id={missingActivity ? activityAnchor : undefined} tabIndex={missingActivity ? -1 : undefined}>
        {!goal.ticket && <>
          {actions && <div className="ticket-heading-meta"><div className="ticket-heading-controls">{actions}</div></div>}
          <h1 id="reports">{title}</h1>
        </>}
        <GoalState goal={goal} projectName={projectName} showMissedStatus={!goal.health_status} />
        {missingActivity && <p className="schedule-muted" role="status">This Goal activity is unavailable.</p>}
        {canTransfer && <GoalOwnership goal={goal} path={path} revision={revision}
          refreshing={refreshing} open={ownershipOpen} onChanged={onChanged} onTransferred={onTransferred} />}
        <ReportGoalHealth label="Goal health" status={goal.health_status} assessment={goal.assessment}
          showReview={false} showAssessment={false}>
          <GoalEvidenceDate evidence={goal.latest_review} label="Reviewed" detail />
          {Date.parse(goal.assessment?.at) !== Date.parse(goal.latest_review?.at) &&
            <GoalEvidenceDate evidence={goal.assessment} label="Assessed" detail />}
        </ReportGoalHealth>
        {goal.description && <div className="goal-description"><Markdown text={goal.description} /></div>}
        {(graphHref || relationships.length > 0) && <RecordRelationships relationships={relationships}
          graphHref={graphHref} editor={{
            editing: Boolean(ownershipOpen && canEditRelationships),
            canAdd: goal.can_add_relationships,
            path: `${mutationPath}/relationships`,
            onChanged,
          }}>
          {workDependencies}
        </RecordRelationships>}
        {goal.state === 'open' && goal.routine_explore_paused && <p className="schedule-muted">
          Routine Explore is paused for {projectName || goal.project}. Scheduled Reviews and Advances follow their saved schedules.
        </p>}
        {nextRun && <p className="goal-next-run">Next {scheduleActions[nextRun.action]} <Timestamp at={nextRun.next_at} /></p>}
        {goal.outcome ? <section className="goal-final-outcome"
          id={targetOutcome ? activityAnchor : undefined} tabIndex={targetOutcome ? -1 : undefined}>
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
        {!goal.ticket && goal.legacy_ticket && <p><BoardLink href={taskHref(goal.legacy_ticket)}>Original goal ticket · {goal.legacy_ticket}</BoardLink></p>}
      </section>
      <ResourceStatus resource={activity} label="goal activity" />
      {evidence && <GoalActivityEvidence goal={evidence} />}
      {goal.reviews && <GoalReviews reviews={goal.reviews} path={path} mutationPath={mutationPath} revision={revision}
        onChanged={onChanged} runs={runs} linkedReview={linkedReview} activityAnchor={activityAnchor} />}
    </div>
    {(showSchedules || runs.length > 0) && <aside className="goal-detail-context record-context-panel" aria-label="Goal scheduling and runs">
      {showSchedules && <GoalSchedules goal={goal} path={mutationPath} onChanged={onChanged} signedIn={signedIn} />}
      {runs.length > 0 && <GoalRuns runs={runs} path={mutationPath} onChanged={onChanged}
        hasReviewHistory={Boolean(goal.reviews)} finished={goal.state !== 'open'}
        targetRun={targetRun} activityAnchor={activityAnchor} />}
    </aside>}
  </div>
  return goal.ticket ? <>
    <TicketDetailHeading ticket={goal.ticket} backLink={backLink} actions={graph ? undefined : actions || undefined}
      titleId={path.startsWith('/tasks/') ? `task-${goal.ticket}` : 'reports'}
      longTitle={goal.title.length >= 70}>{title}</TicketDetailHeading>
    {body}
  </> : body
}

function goalReceiptHref(evidence) {
  return markdownHref(evidence?.url) || (evidence?.event_id ? eventHref(evidence.event_id) : null)
}

export function GoalListRow({ goal, href, signedIn, projectName, original, showCreated, showState,
  heading, headingId, children, onOpen }) {
  const ticket = original ? goal.key : goal.legacy_ticket
  const review = signedIn ? goal.latest_review : null
  const receipt = goalReceiptHref(review)
  const hasReviewNote = Boolean(review?.note?.trim())
  const lastActivity = !review?.at && (goal.last_activity_at || goal.last_completed_at)
  const mode = goal.idle_advance?.enabled ? (ticket ? 'keep exploring' : 'Advance when idle') : null
  const title = <MarkdownInline text={goal.title || goal.summary} links={false} />
  return <OverviewListRow heading={heading} headingId={headingId}
    title={href ? <BoardLink href={href} onClick={onOpen}>{title}</BoardLink> : title}>
    <div className="goal-list-meta">
      <ReportGoalHealth status={goal.health_status} assessment={goal.assessment} showReview={false} />
      {goal.deadline_missed && !Object.hasOwn(goal, 'health_status') && <strong>Deadline missed</strong>}
      {showState && Object.hasOwn(goalStates, goal.state) && <strong>{goalStates[goal.state]}</strong>}
      <GoalPerson person={goal.owner} profile={goal.owner_profile || goal.profile} />
      {projectName && <span>{projectName}</span>}
      {original && goal.kind && <span>{goal.kind === 'standing' ? 'Standing goal' : 'Dated goal'}</span>}
      {goal.deadline && <span>Deadline <time dateTime={goal.deadline}>{goal.deadline}</time> Pacific</span>}
      {showCreated && goal.created_at && <span>Created <ReportTime at={goal.created_at} /></span>}
    </div>
    {(mode || ticket || review?.at || receipt || lastActivity) && <div className="goal-list-meta goal-list-context">
      {mode && <span>{mode}</span>}
      {ticket && <BoardLink href={taskHref(ticket)} aria-label={`Original goal ticket ${ticket}`}>{ticket}</BoardLink>}
      {receipt ? <BoardLink href={receipt}>Last review{review.at && <> <ReportTime at={review.at} linked /></>}</BoardLink>
        : review?.at && <span>Last review <ReportTime at={review.at} /></span>}
      {lastActivity && <span>{goal.last_activity_at ? 'Last activity' : 'Last completed check'} <ReportTime at={lastActivity} /></span>}
    </div>}
    {signedIn && Object.hasOwn(goal, 'latest_review') && (
      <p className={hasReviewNote ? 'goal-review-note' : 'goal-review-note goal-review-note-empty'}>
        {hasReviewNote ? <MarkdownInline text={review.note} links={false} />
          : review ? 'No review note recorded.' : 'No scheduled review recorded.'}
      </p>
    )}
    {children}
  </OverviewListRow>
}

const recentKinds = { review: ['Reviewed', FileCheck], explore: ['Advanced', Compass], state: ['State changed', CircleDot] }

function RecentGoalActivity({ resource, project, route, goalTickets }) {
  const items = resource.data?.recent_activity?.filter(item =>
    Object.hasOwn(recentKinds, item.kind) && (item.goal_id || item.legacy_ticket))
  if (!items && !resource.pending && !resource.error) return null
  return <section className="feed-section recent-goal-activity" aria-labelledby="recent-goal-activity-title">
    <h2 id="recent-goal-activity-title">Recent Goal activity</h2>
    <ResourceStatus resource={resource} label="recent Goal activity" />
    {items?.length === 0 && <p className="report-note">No recent Goal activity.</p>}
    {items?.length > 0 && <ol className="event-list" role="list">
      {items.map(item => {
        const ticket = item.goal_id ? goalTickets.get(item.goal_id) : item.legacy_ticket
        const goalHref = ticket ? goalTicketHref(ticket, project, route)
          : goalsHref(project, item.goal_id, route)
        let href = goalHref
        if (item.event_id) {
          // Opening a Goal records an Activity event without a run or final outcome.
          href = item.kind === 'state' && item.state === 'open' ? eventHref(item.event_id)
            : goalHref + '&' + new URLSearchParams({ 'goal-event': item.event_id })
        }
        const [label, Icon] = recentKinds[item.kind]
        return <li className="event-row ticket-event-row goal-activity-row" key={`${item.goal_id || item.legacy_ticket}:${item.event_id}`}>
          <InlineMedia><Icon size={14} aria-hidden="true" focusable="false" /></InlineMedia>
          <div className="ticket-event-content">
            <h3 className="activity-result"><BoardLink href={href}><MarkdownInline text={item.title} links={false} /></BoardLink></h3>
            <p className="event-meta">
              <span>{item.kind === 'state' ? goalStates[item.state] || label : label}</span>
              {item.actor && <InlineProfile className="goal-activity-actor" nameClassName="goal-activity-actor-name"
                name={profileName(item.actor, item.actor_profile)} avatarUrl={item.actor_profile?.avatar_url} />}
              {item.at && <ReportTime at={item.at} />}
            </p>
            {item.note && <p className="goal-review-note"><MarkdownInline text={item.note} links={false} /></p>}
          </div>
        </li>
      })}
    </ol>}
  </section>
}

export default function Goals({ project, projects, goalId, legacy, ticket, agent, from, status, sort, signedIn, revision, onFilter, detailContext }) {
  const board = useBoardLocation()
  const activityEvent = /^#goal-event-([1-9][0-9]{0,18})$/.exec(board?.location.hash || '')?.[1]
  const navigate = useBoardNavigation()
  const requestedStatus = goalFilters.some(option => option.value === status) ? status : undefined
  const filter = requestedStatus || 'open'
  const order = goalSortOptions.some(([value]) => value === sort) ? sort : ''
  const route = { agent, from, status: requestedStatus, sort: order }
  const selected = ticket || goalId || legacy
  const listHref = goalsHref(project, null, route)
  const listElement = useRef(null)
  const listHeading = useRef(null)
  const returnFocus = useRef(null)
  const summaryScope = projectFilters(project)
  const watching = from === 'watching' && Boolean(agent)
  const list = useResource(!selected ? queryPath('/goals', { project }) : null, revision)
  const goals = list.data?.items || []
  const sourceTicket = ticket || (!goalId && /^[A-Z][A-Z0-9]{0,7}-[1-9]\d{0,18}$/.test(legacy || '') ? legacy : null)
  const path = sourceTicket ? `/tasks/${encodeURIComponent(sourceTicket)}/goal`
    : goalId ? `/goals/${encodeURIComponent(goalId)}` : null
  const page = useResource(path, revision)
  const missingTicketGoal = Boolean(ticket) && page.error?.status === 404
  const ticketPage = useResource(missingTicketGoal ? `/tasks/${encodeURIComponent(ticket)}` : null, revision)
  const fallbackTicket = ticketPage.data?.task
  const detail = page.data?.goal || page.data
  const activityKey = detail?.legacy_ticket || legacy
  const legacyFallback = legacy && !goalId && !ticket && (!path || page.error?.status === 404)
  const readScopedActivity = !selected || watching || legacyFallback
  const readRecent = !selected && signedIn
  // Keep the unfiltered original goals for the owner picker while asking the
  // server for the latest activity within a manually selected owner's scope.
  const separateRecent = readRecent && agent && !from
  const recentFilters = readRecent && !separateRecent ? { include_recent: true, limit: 20 } : undefined
  const activity = useResource(readScopedActivity || detail?.legacy_ticket ? queryPath('/reports/goal-activity',
    readScopedActivity ? { ...summaryScope, owner: from ? agent : undefined, watching: watching || undefined, ...recentFilters }
      : { project: detail.project },
  ) : null, revision)
  const ownerRecent = useResource(separateRecent ? queryPath('/reports/goal-activity', {
    ...summaryScope, owner: agent, include_recent: true, limit: 20,
  }) : null, revision)
  const recent = separateRecent ? ownerRecent : activity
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
  const items = [...goals.filter(goal => !watchedKeys || watchedKeys.has(goal.legacy_ticket)), ...originals]
    .filter(goal => (!agent || goal.owner === agent) && (filter === 'all' || goal.state === filter))
    .sort((left, right) => compareGoalValues(sortValue(left, order), sortValue(right, order))
      || (order ? goalOrder.compare(left.ticket || left.key || left.goal_id, right.ticket || right.key || right.goal_id) : 0))
  const projectName = prefix => projectTitle(projects, prefix)
  const unavailable = ((legacyFallback || watching) && activity.data && selected && !evidence)
    || (agent && detail && detail.owner !== agent)
  const showsDetail = detail && visible && !unavailable
  const canonicalHref = !ticket && !page.pending && !page.error && showsDetail && detail.ticket
    ? goalTicketHref(detail.ticket, project, route) : null
  useEffect(() => {
    if (canonicalHref) navigate?.(canonicalHref, { replace: true, reveal: Boolean(activityEvent), preserveHash: true })
  }, [activityEvent, canonicalHref, navigate])
  const showsList = !selected && list.data && (!watching || activity.data)
  useLayoutEffect(() => {
    const previous = returnFocus.current
    if (!previous) return
    if (previous.listHref !== listHref || (selected && selected !== previous.record)) {
      returnFocus.current = null
      return
    }
    if (selected) {
      // Invalidate the settled list while its request is disabled on detail.
      // Back must wait for a fresh list even at the same board revision.
      if (!previous.refreshRequested) {
        previous.refreshRequested = true
        list.retry()
      }
      return
    }
    if (list.pending || activity.pending) return
    const frame = window.requestAnimationFrame(() => {
      returnFocus.current = null
      const focused = document.activeElement
      if (focused !== document.body && focused !== listHeading.current) return
      const link = Array.from(listElement.current?.querySelectorAll('a[href]') || [])
        .find(item => item.getAttribute('href') === previous.href)
      if (!link) {
        listHeading.current?.focus()
        return
      }
      link.focus({ preventScroll: true })
      window.scrollBy(0, link.getBoundingClientRect().top - previous.offset)
    })
    return () => window.cancelAnimationFrame(frame)
  }, [activity.pending, list.pending, list.retry, listHref, selected])

  function rememberGoal(event, record) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    const link = event.currentTarget
    returnFocus.current = { href: link.getAttribute('href'), record, listHref, offset: link.getBoundingClientRect().top }
  }
  const context = new URLSearchParams(detailContext)
  const detailHref = showsDetail && (detail.ticket
    ? `${ticketDetailHref(detail.ticket, context, project)}&view=goal`
    : goalsHref(project, detail.goal_id, route))
  const graphHref = signedIn && detailHref ? recordGraphHref(detailHref) : undefined
  const graph = Boolean(graphHref && context.get('graph') === 'true')
  const fromSearch = ticketSearchOrigin(context)
  const fromDecision = context.has('decision-request')
  const backLink = <BackLink className="back-link" href={fromSearch ? searchHref(fromSearch)
    : fromDecision ? decisionsHref(context.get('decision-scope')) : listHref}>
    {fromSearch ? 'Back to Search results' : fromDecision ? 'Return to Inbox' : 'Back to Goals'}
  </BackLink>
  const sharedTicketHeading = Boolean((showsDetail && detail.ticket) || fallbackTicket)
  const detailRead = missingTicketGoal ? ticketPage : page
  const loadingTicket = ticket && !unavailable && !showsDetail && !fallbackTicket && showPendingTicketNavigation(detailRead)
  const navigationTicket = (showsDetail && detail.ticket)
    || ((loadingTicket || (fallbackTicket && fallbackTicket.record_kind !== 'knowledge')) && ticket)
  function refreshTransferredGoal() {
    page.retry()
    if (agent) {
      const unfiltered = { status: requestedStatus, sort: order }
      const href = detail.ticket ? goalTicketHref(detail.ticket, project, unfiltered) : goalsHref(project, detail.goal_id, unfiltered)
      navigate?.(href, { replace: true, reveal: false, preserveHash: true })
    }
  }
  return <section className={`reports goal-activity${selected ? ' record-detail-frame' : ''}`} aria-label="Goals">
    {navigationTicket && <TicketDetailNavigation ticket={navigationTicket}
      currentHref={ticketDetailHref(navigationTicket, detailContext, project)}
      hasGoal={!fallbackTicket || Boolean(ticketPage.data.goal_ticket)} current="goal" graphHref={graph ? graphHref : undefined} graph={graph} />}
    {selected ? !sharedTicketHeading && backLink
      : from && <BackLink className="back-link" href={`#reports?${new URLSearchParams({ ...summaryScope, view: from })}`}>
        Back to Reports
      </BackLink>}
    {!showsDetail && !fallbackTicket && <div className={`page-heading${!selected && !from ? ' goal-list-heading' : ''}`}>
      <h1 id="reports" ref={listHeading} tabIndex={selected ? undefined : -1}>Goals</h1>
    </div>}
    <ResourceStatus resource={list} label="goals" />
    <ResourceStatus resource={detailRead} label="goal" />
    {!showsDetail && !(showsList && readRecent && !separateRecent) && <ResourceStatus resource={activity} label="goal activity" />}
    {unavailable && <p className="section-message" role="status">This goal is unavailable in the selected view.</p>}
    {showsDetail && <GoalDetail key={detail.goal_id} goal={detail} projectName={projectName(detail.project)} path={path}
      revision={revision} refreshing={page.pending} onChanged={page.retry} onTransferred={refreshTransferredGoal}
      activity={activity} evidence={evidence} signedIn={signedIn} backLink={backLink} activityEvent={activityEvent}
      graph={graph} graphHref={graphHref} detailHref={detailHref} />}
    {fallbackTicket && <>
      <TicketDetailHeading ticket={ticket} backLink={backLink} titleId={`task-${ticket}`}
        longTitle={fallbackTicket.title.length >= 70}>
        <MarkdownInline text={fallbackTicket.title} links={false} />
      </TicketDetailHeading>
      <p className="section-message" role="status">This ticket has no saved goal.</p>
    </>}
    {legacyFallback && evidence && <div className="goal-detail">
      <section className="goal-section schedule-panel" aria-label="Original goal">
        <h2><TaskLink reference={evidence.key} title={evidence.summary} /></h2>
        <OriginalGoalContext goal={evidence} projectName={projectName(evidence.project)} />
      </section>
      <GoalActivityEvidence goal={evidence} />
    </div>}
    {showsList && (
      <ReportsLayout sidebar={readRecent && <RecentGoalActivity resource={recent} project={project} route={route}
        goalTickets={new Map(goals.map(goal => [goal.goal_id, goal.ticket]))} />}>
        <SegmentedControl className="goal-state-filter" label="Goal status" value={filter} options={goalFilters}
          onChange={value => onFilter(goalsHref(project, null, { ...route, status: value }))} />
        <div className="goal-activity-filters">
          {!from && owners.length > 0 && <label>Owner<span className="embedded-picker">
            <select aria-label="Owner" value={agent || ''}
              onChange={event => onFilter(goalsHref(project, null, { ...route, agent: event.target.value }))}>
              <option value="">All owners</option>
              {owners.map(([owner, name]) => <option key={owner} value={owner}>{name}</option>)}
            </select>
            <ChevronDown size={14} aria-hidden="true" focusable="false" />
          </span></label>}
          <label>Sort by<span className="embedded-picker">
            <select aria-label="Sort Goals" value={order}
              onChange={event => onFilter(goalsHref(project, null, { ...route, sort: event.target.value }))}>
              {goalSortOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
            <ChevronDown size={14} aria-hidden="true" focusable="false" />
          </span></label>
        </div>
        {items.length > 0 ? <ul ref={listElement} className="goal-activity-list" role="list" aria-label="Goal outcomes">
          {items.map(goal => {
            const source = goal.goal_id ? goal.ticket : goal.key
            const href = source ? goalTicketHref(source, project, route) : goalsHref(project, goal.goal_id, route)
            const Row = signedIn ? GoalRow : GoalListRow
            return <Row key={goal.goal_id || goal.key} goal={goal} signedIn={signedIn}
              original={!goal.goal_id} projectName={project ? undefined : projectName(goal.project)}
              showCreated={order === 'created'} showState={filter === 'all'}
              href={href} onOpen={event => rememberGoal(event, source || goal.goal_id)} />
          })}
        </ul> : (activity.data || (!activity.pending && !activity.error)) && <p className="section-message" role="status">
          {filter === 'all' ? 'No goals in the selected projects.' : `No ${goalStates[filter].toLowerCase()} goals in the selected projects.`}
        </p>}
      </ReportsLayout>
    )}
  </section>
}
