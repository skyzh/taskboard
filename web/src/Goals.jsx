import React, { useState } from 'react'
import { BoardLink, useContentTitle } from './BoardNavigation.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { goalsHref } from './projectScope.js'
import { asDeviceDate, useScheduleSave } from './Schedules.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import { EvidenceLinks, LoadMore, ResourceStatus, Status, TaskLink, Timestamp, eventHref, profileName, taskHref } from './shared.jsx'
import { markdownHref } from './sourceLinks.js'

const goalStates = { open: 'Open', completed: 'Completed', stopped: 'Stopped' }
const goalStateOrder = Object.keys(goalStates)
const goalFilters = [{ value: 'all', label: 'All' }, ...goalStateOrder.map(value => ({ value, label: goalStates[value] }))]
const scheduleStates = { active: 'Active', paused: 'Paused', canceled: 'Canceled' }
const scheduleActions = { advance: 'Advance', review: 'Review' }

function nextReviewTime(goal) {
  let earliest = Number.MAX_SAFE_INTEGER
  for (const schedule of goal.schedules || []) {
    if (schedule.action !== 'review' || schedule.state !== 'active') continue
    const time = Date.parse(schedule.next_at)
    if (Number.isFinite(time)) earliest = Math.min(earliest, time)
  }
  return earliest
}

function sortedGoals(items, filter) {
  return items.filter(goal => filter === 'all' || goal.state === filter)
    .map(goal => ({ goal, rank: goalStateOrder.indexOf(goal.state), review: goal.state === 'open' ? nextReviewTime(goal) : 0 }))
    .sort((left, right) => left.rank - right.rank || left.review - right.review)
    .map(item => item.goal)
}

function ownerName(owner, profile) {
  if (!owner) return 'Unassigned'
  return typeof owner === 'string' ? profileName(owner, profile) : profileName(owner.id, owner)
}

function GoalState({ goal }) {
  return <p className="event-meta">
    <strong>{goalStates[goal.state]}</strong>
    {goal.deadline && <span>Deadline <time dateTime={goal.deadline}>{goal.deadline}</time> Pacific</span>}
    {goal.deadline_missed && <strong>Deadline missed</strong>}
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
  return <section className="panel schedule-panel" aria-label="Goal schedules">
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
      {evidence.actor && <span>{ownerName(evidence.actor, evidence.actor_profile)}</span>}
      {source && <BoardLink href={source}>{linkLabel}</BoardLink>}
    </p>}
    {evidence.note && <Markdown text={evidence.note} />}
    {evidence.details && evidence.details !== evidence.note && <Markdown text={evidence.details} />}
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

function GoalRuns({ runs, path, onChanged, advanceOnly }) {
  return <section className="panel schedule-panel" aria-label="Goal run history">
    <h2>{advanceOnly ? 'Advance run history' : 'Run history'}</h2>
    {runs?.length ? <ol className="event-list" role="list">
      {runs.map(run => <li className="event-row" key={run.key}>
        <h3>{scheduleActions[run.action]}{run.due_at && <> due <Timestamp at={run.due_at} /></>}</h3>
        <GoalRunTiming run={run} />
        <FinalReportDecision decision={run.final_report_decision} path={path} runKey={run.key} onChanged={onChanged} />
      </li>)}
    </ol> : <p className="schedule-muted">{advanceOnly ? 'No Advance runs recorded yet.' : 'No runs recorded yet.'}</p>}
  </section>
}

const reviewStates = { pending: 'Pending', missed: 'Missed', completed: 'Completed' }

function GoalReviews({ reviews, path, revision, onChanged, runs }) {
  const page = useLoadedPages(path + '/reviews', {}, revision, { firstPage: reviews })
  const decisions = new Map(runs.map(run => [run.key, run.final_report_decision]))
  const available = ![401, 403, 404].includes(page.error?.status)
  const items = available ? page.data?.items : null
  return <section className="panel schedule-panel" aria-label="Goal review history">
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

function GoalDetail({ goal, path, revision, onChanged }) {
  useContentTitle(goal.title)
  const dependencies = new Map(goal.linked_work_dependencies?.map(item => [item.source.key, item]))
  const finalReport = goal.outcome?.report
  const showMissingOutcome = goal.state !== 'open' || Object.hasOwn(goal, 'outcome')
  const runs = goal.runs || []
  const otherRuns = goal.reviews ? runs.filter(run => run.action !== 'review') : runs
  const history = <GoalRuns runs={otherRuns} path={path} onChanged={onChanged} advanceOnly={Boolean(goal.reviews)} />
  return <>
    <section className="panel schedule-panel" aria-label="Goal outcome">
      <h1 id="reports"><MarkdownInline text={goal.title} links={false} /></h1>
      <GoalState goal={goal} />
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
      <dl className="schedule-summary">
        <div><dt>Owner</dt><dd>{ownerName(goal.owner, goal.owner_profile)}</dd></div>
        <div><dt>Project</dt><dd>{goal.project}</dd></div>
      </dl>
      {goal.completion_check && <section><h2>Completion check</h2><Markdown text={goal.completion_check} /></section>}
      {goal.idle_advance?.enabled && <section><h2>Advance when idle</h2>
        {goal.idle_advance.criterion && <Markdown text={goal.idle_advance.criterion} />}
      </section>}
      {goal.legacy_ticket && <p><BoardLink href={taskHref(goal.legacy_ticket)}>Original goal ticket · {goal.legacy_ticket}</BoardLink></p>}
    </section>
    {goal.reviews && <GoalReviews reviews={goal.reviews} path={path} revision={revision} onChanged={onChanged} runs={runs} />}
    <section className="panel schedule-panel" aria-label="Linked work">
      <h2>Linked work</h2>
      {goal.linked_work?.length ? <ul className="event-list" role="list">
        {goal.linked_work.map(work => <li key={work.ticket} className="event-row">
          <p><TaskLink reference={work.ticket} title={work.title} /></p>
          <p className="event-meta"><span>{ownerName(work.owner, work.owner_profile)}</span><Status state={work.state} /></p>
          {dependencies.has(work.ticket) && <WorkPrerequisite dependency={dependencies.get(work.ticket)} />}
          <LinkedWorkDetails work={work} />
        </li>)}
      </ul> : <p className="schedule-muted">No linked work yet.</p>}
    </section>
    {otherRuns.length > 0 && history}
    <GoalSchedules goal={goal} path={path} onChanged={onChanged} />
    {otherRuns.length === 0 && history}
  </>
}

export default function Goals({ project, goalId, revision }) {
  const [filter, setFilter] = useState('all')
  const path = goalId ? '/goals/' + encodeURIComponent(goalId) : queryPath('/goals', { project })
  const page = useResource(path, revision)
  const detail = goalId && (page.data?.goal || page.data)
  const items = !goalId && page.data ? sortedGoals(page.data.items, filter) : []
  return <section className="reports goal-activity" aria-label="Goals">
    {goalId && <BoardLink className="back-link" href={goalsHref(project)}>Back to Goals</BoardLink>}
    {!detail && <h1 id="reports">Goals</h1>}
    <ResourceStatus resource={page} label={goalId ? 'goal' : 'goals'} />
    {detail && <GoalDetail goal={detail} path={path} revision={revision} onChanged={page.retry} />}
    {!goalId && page.data && <>
      <SegmentedControl className="goal-state-filter" label="Goal status" value={filter} options={goalFilters} onChange={setFilter} />
      {items.length > 0 ? <ul className="goal-activity-list" role="list" aria-label="Goal outcomes">
        {items.map(goal => <li className="goal-activity-row" key={goal.goal_id}>
          <h2><BoardLink href={goalsHref(project, goal.goal_id)}><MarkdownInline text={goal.title} links={false} /></BoardLink></h2>
          <GoalState goal={goal} />
          <p className="goal-activity-context">{ownerName(goal.owner, goal.owner_profile)} · {goal.project}</p>
        </li>)}
      </ul> : <p className="section-message" role="status">
        {filter === 'all' ? 'No goals in the selected projects.' : `No ${goalStates[filter].toLowerCase()} goals in the selected projects.`}
      </p>}
    </>}
  </section>
}
