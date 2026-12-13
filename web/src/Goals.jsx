import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ChevronDown, CircleDot, Compass, FileCheck } from 'lucide-react'
import AgentFilter from './AgentFilter.jsx'
import { BackLink, BoardLink, useBoardLocation, useBoardNavigation, useContentTitle } from './BoardNavigation.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import DateCountStrip from './DateCountStrip.jsx'
import GoalActivityEvidence from './GoalActivity.jsx'
import GoalRow, { GoalEvidenceDate } from './GoalRow.jsx'
import { decisionsHref, InboxReply } from './InboxReceiptActions.jsx'
import TicketDetailNavigation, { TicketDetailHeading, showPendingTicketNavigation, ticketDetailHref } from './TicketDetailNavigation.jsx'
import { WatchDeliveryButtons, ticketWatchMode } from './TicketWatchControl.jsx'
import InlineMedia from './InlineMedia.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { goalsHref, goalTicketHref, projectFilters, projectTitle } from './projectScope.js'
import { searchHref, ticketSearchOrigin } from './searchRoutes.js'
import { useScheduleSave } from './Schedules.jsx'
import ReportGoalHealth from './ReportGoalHealth.jsx'
import { recordRelationshipRows, RecordGraph, DetailRelationships, recordGraphHref } from './RecordGraph.jsx'
import RecordFeedback from './RecordFeedback.jsx'
import ReportSearch from './ReportSearch.jsx'
import ReportsLayout from './ReportsLayout.jsx'
import { ReportTime, useReportDay } from './ReportTime.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import { goalHealthLabels, EvidenceLinks, GoalAssessmentDetails, InlineProfile, LoadMore, LastReported, ResourceStatus, Status, TaskLink, Timestamp, eventHref, profileName, taskHref } from './shared.jsx'
import { markdownHref } from './sourceLinks.js'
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
  return <InlineProfile name={ownerName(person, profile)} kind={profile?.kind ?? person?.kind} avatarUrl={profile?.avatar_url ?? person?.avatar_url}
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

export function GoalSchedules({ goal, signedIn }) {
  const schedules = goal.schedules || []
  const setup = goal.work_setup
  const visibleSchedules = schedules.filter(schedule =>
    setup?.advance_owner !== 'others' || setup.advance_mode || schedule.action !== 'advance' || schedule.state !== 'paused')
  const idle = goal.idle_advance?.enabled
  const savedAdvance = setup ? advanceChoice(setup)
    : idle ? (goal.idle_advance.criterion ? idleWithCondition : 'idle') : null
  const stoppingCriterion = savedAdvance === idleWithCondition
    ? (setup ? setup.stopping_criterion : goal.idle_advance.criterion) : null
  const scheduledAdvance = visibleSchedules.some(schedule => schedule.action === 'advance' &&
    (schedule.state === 'active' || !setup && schedule.state === 'paused'))
  const scheduleType = savedAdvance || scheduledAdvance ? 'advance' : 'review'

  return <section className="goal-section schedule-panel" aria-label="Goal schedules">
    <h2>Schedules</h2>
    {(setup || idle || schedules.some(schedule => schedule.state !== 'canceled')) && <dl className="schedule-summary">
      <div><dt>Saved schedule</dt><dd>{goalScheduleModes[scheduleType]}</dd></div>
      {savedAdvance && <div><dt>Advance cadence</dt><dd>{advanceModes[savedAdvance]}</dd></div>}
      {stoppingCriterion && <div className="goal-stop-condition">
        <dt>Keep exploring until</dt>
        <dd>{setup ? <MarkdownInline text={stoppingCriterion} /> : <Markdown text={stoppingCriterion} />}</dd>
      </div>}
    </dl>}
    {!schedules.length && !idle && !setup && <p className="schedule-muted">No schedules yet.</p>}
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
          {schedule.legacy_ticket && signedIn &&
            <BoardLink href={taskHref(schedule.legacy_ticket)}>Review schedule on {schedule.legacy_ticket}</BoardLink>}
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
    <InboxReply disabled={!choice} busy={pending}>{pending ? 'Recording…' : 'Record decision'}</InboxReply>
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
      {' '}<Status state={target.state} /> <LastReported task={target} />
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
    <p className="event-meta"><GoalPerson person={work.owner} profile={work.owner_profile} /><Status state={work.state} /><LastReported task={work} /></p>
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

function GoalDetail({ goal, projectName, path, revision, refreshing, onChanged, activity, evidence,
  signedIn, backLink, activityEvent, graph, graphHref, detailHref }) {
  useContentTitle(goal.title)
  const mutationPath = '/goals/' + encodeURIComponent(goal.goal_id)
  const dependencies = new Map(goal.linked_work_dependencies?.map(item => [item.source.key, item]))
  const finalReport = goal.outcome?.report
  const showMissingOutcome = goal.state !== 'open' || Object.hasOwn(goal, 'outcome')
  const runs = goal.runs || []
  const targetRun = runs.find(run => (!goal.reviews || run.action !== 'review')
    && matchesGoalEvent(run.completed_event_id, activityEvent))
  const targetOutcome = matchesGoalEvent(goal.outcome?.event_id, activityEvent)
  // A linked receipt may be outside the first page of Reviews.
  const reviewPath = activityEvent && goal.reviews && !targetRun && !targetOutcome
    ? queryPath(path + '/reviews', { event_id: activityEvent }) : null
  const reviewLookup = useResource(reviewPath, revision)
  const linkedReview = reviewLookup.data?.items?.find(review => reviewMatchesEvent(review, activityEvent))
  const activityAnchor = activityEvent ? 'goal-event-' + activityEvent : undefined
  const missingActivity = Boolean(activityAnchor && !targetRun && !targetOutcome && !linkedReview && !reviewLookup.pending)
  const showSchedules = Boolean(goal.schedules?.length || goal.idle_advance?.enabled || goal.work_setup)
  const nextRun = goal.schedules?.filter(schedule => schedule.state === 'active' && schedule.next_at)
    .sort((left, right) => Date.parse(left.next_at) - Date.parse(right.next_at))[0]
  const title = <MarkdownInline text={goal.title} links={false} />
  const watchPath = signedIn && goal.ticket ? `/goals/${encodeURIComponent(goal.ticket)}/watch` : null
  const actions = watchPath && <div className="ticket-heading-actions">
    <WatchDeliveryButtons key={watchPath} path={watchPath} reference={`Goal ${goal.ticket}`}
      mode={ticketWatchMode(goal)} pending={refreshing} onChanged={() => onChanged()} />
  </div>
  const work = (goal.linked_work || []).map(item => ({
    key: item.ticket, title: item.title, state: item.state, url: taskHref(item.ticket),
    reported_progress: item.reported_progress,
  }))
  const linkedWork = (goal.linked_work || []).map((item, index) => ({
    label: 'Linked work', reverseLabel: 'Contributes to', node: work[index],
    details: <LinkedWorkDetails work={item} dependency={dependencies.get(item.ticket)} />,
  }))
  const relationships = [...recordRelationshipRows(goal), ...linkedWork]
  const workDependencies = linkedWork.length > 0 && <details>
    <summary>Linked work dependencies</summary>
    <DependencyGraph items={goal.linked_work_dependencies || []} contributors={work} />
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
          <h1 id="reports" className="record-ticket-title">{title}</h1>
        </>}
        <GoalState goal={goal} projectName={projectName} showMissedStatus={!goal.health_status} />
        {missingActivity && <p className="schedule-muted" role="status">This Goal activity is unavailable.</p>}
        <ReportGoalHealth label="Goal health" status={goal.health_status} assessment={goal.assessment}
          showReview={false} showAssessment={false}>
          <GoalEvidenceDate evidence={goal.latest_review} label="Reviewed" detail />
          {Date.parse(goal.assessment?.at) !== Date.parse(goal.latest_review?.at) &&
            <GoalEvidenceDate evidence={goal.assessment} label="Assessed" detail />}
        </ReportGoalHealth>
        {goal.description && <div className="goal-description"><Markdown text={goal.description} /></div>}
        <RecordFeedback recordKey={goal.ticket} feedback={goal.feedback} signedIn={signedIn} onChanged={onChanged} />
        <DetailRelationships relationships={relationships}
          graphHref={graphHref}>
          {workDependencies}
        </DetailRelationships>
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
      {showSchedules && <GoalSchedules goal={goal} signedIn={signedIn} />}
      {runs.length > 0 && <GoalRuns runs={runs} path={mutationPath} onChanged={onChanged}
        hasReviewHistory={Boolean(goal.reviews)} finished={goal.state !== 'open'}
        targetRun={targetRun} activityAnchor={activityAnchor} />}
    </aside>}
  </div>
  return goal.ticket ? <>
    <TicketDetailHeading ticket={goal.ticket} backLink={backLink} actions={graph ? undefined : actions || undefined}
      titleId={path.startsWith('/tasks/') ? `task-${goal.ticket}` : 'reports'}
      title={goal.title}>{title}</TicketDetailHeading>
    {body}
  </> : body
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
        return <li className="event-row ticket-event-row goal-activity-row"
          key={`${item.goal_id || item.legacy_ticket}:${item.event_id ?? `${item.kind}:${item.state}:${item.at}`}`}>
          <InlineMedia><Icon size={14} aria-hidden="true" focusable="false" /></InlineMedia>
          <div className="ticket-event-content">
            <h3 className="activity-result"><BoardLink href={href}><MarkdownInline text={item.title} links={false} /></BoardLink></h3>
            <p className="event-meta">
              <span>{item.kind === 'state' ? goalStates[item.state] || label : label}</span>
              {item.actor && <InlineProfile className="goal-activity-actor" nameClassName="goal-activity-actor-name"
                name={profileName(item.actor, item.actor_profile)} kind={item.actor_profile?.kind} avatarUrl={item.actor_profile?.avatar_url} />}
              {item.at && <ReportTime at={item.at} />}
            </p>
            {item.note && <p className="goal-review-note"><MarkdownInline text={item.note} links={false} /></p>}
          </div>
        </li>
      })}
    </ol>}
  </section>
}

export default function Goals({ allLabel, query, health, project, projects, goalId, legacy, ticket, agent, from, watchingOnly = true, status, sort, signedIn, revision, onFilter, detailContext }) {
  const board = useBoardLocation()
  const activityEvent = /^#goal-event-([1-9][0-9]{0,18})$/.exec(board?.location.hash || '')?.[1]
  const navigate = useBoardNavigation()
  const requestedStatus = goalFilters.some(option => option.value === status) ? status : undefined
  const filter = requestedStatus || 'open'
  const sorts = allLabel ? [['', 'At risk first'], ['recent', 'Recent activity'], ...goalSortOptions.slice(1)] : goalSortOptions
  const order = sorts.some(([value]) => value === sort) ? sort : ''
  const search = allLabel ? query?.trim().toLowerCase() : ''
  const risk = allLabel && Object.hasOwn(goalHealthLabels, health) ? health : ''
  const route = { agent, from, watchingOnly, status: requestedStatus, sort: order, query, health }
  const selected = ticket || goalId || legacy
  const listHref = goalsHref(project, null, route)
  const listElement = useRef(null)
  const listHeading = useRef(null)
  const returnFocus = useRef(null)
  const summaryScope = projectFilters(project)
  const watching = from === 'watching' && watchingOnly && Boolean(agent)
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
  const readRecent = !selected && (!watching || signedIn)
  // Keep the unfiltered original goals for the owner picker while asking the
  // server for the latest activity within a manually selected owner's scope.
  const separateRecent = readRecent && agent && !watching
  const recentFilters = readRecent && !separateRecent ? { include_recent: true, limit: 20 } : undefined
  const activity = useResource(readScopedActivity || detail?.legacy_ticket ? queryPath('/reports/goal-activity',
    readScopedActivity ? { ...summaryScope, owner: watching || selected ? agent : undefined, watching: watching || undefined, ...recentFilters }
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
    .concat(originals.filter(goal => goal.owner).map(goal => [goal.owner, ownerName(goal.owner, goal.profile)])))]
    .sort((left, right) => left[1].localeCompare(right[1]))
    .map(([id, name]) => ({ id, name }))
  const items = [...goals.filter(goal => !watchedKeys || watchedKeys.has(goal.legacy_ticket)), ...originals]
    .filter(goal => (!agent || goal.owner === agent) && (filter === 'all' || goal.state === filter))
    .filter(goal => (!risk || goal.health_status === risk) && (!search ||
      [goal.title, goal.summary, goal.ticket, goal.key, goal.goal_id].some(value => String(value ?? '').toLowerCase().includes(search))))
    .sort((left, right) => (allLabel && !order && Number(right.health_status === 'at_risk') - Number(left.health_status === 'at_risk'))
      || compareGoalValues(sortValue(left, order), sortValue(right, order))
      || (order ? goalOrder.compare(left.ticket || left.key || left.goal_id, right.ticket || right.key || right.goal_id) : 0))
  const recentActivity = readRecent && <RecentGoalActivity resource={recent} project={project} route={route}
    goalTickets={new Map(goals.map(goal => [goal.goal_id, goal.ticket]))} />
  const filters = <>
    <SegmentedControl className="goal-state-filter" label="Goal status" value={filter} options={goalFilters}
      onChange={value => onFilter(goalsHref(project, null, { ...route, status: value }))} />
    <div className="goal-activity-filters">
      <label>Agent<span className="embedded-picker">
        <AgentFilter agent={agent} options={owners}
          onChange={value => onFilter(goalsHref(project, null, { ...route, agent: value, watchingOnly: false }))} />
        <ChevronDown size={14} aria-hidden="true" focusable="false" />
      </span></label>
      <label>Sort by<span className="embedded-picker">
        <select aria-label="Sort Goals" value={order}
          onChange={event => onFilter(goalsHref(project, null, { ...route, sort: event.target.value }))}>
          {sorts.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <ChevronDown size={14} aria-hidden="true" focusable="false" />
      </span></label>
    </div>
  </>
  const projectName = prefix => projectTitle(projects, prefix)
  const unavailable = ((legacyFallback || watching) && activity.data && selected && !evidence)
    || (agent && detail && detail.owner !== agent)
  const showsDetail = detail && visible && !unavailable
  const canonicalHref = !ticket && !page.pending && !page.error && showsDetail && detail.ticket
    ? goalTicketHref(detail.ticket, project, route) : null
  useEffect(() => {
    if (canonicalHref) navigate?.(canonicalHref, { replace: true, reveal: Boolean(activityEvent), preserveHash: true })
  }, [activityEvent, canonicalHref, navigate])
  const showsList = !selected && list.data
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
  const graphHref = detailHref && Array.isArray(detail.relationships) ? recordGraphHref(detailHref) : undefined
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
  const detailClasses = selected ? ` record-detail-frame${graph ? '' : ' record-detail-typography'}` : ''
  return <section className={`reports goal-activity${detailClasses}`} aria-label="Goals">
    {navigationTicket && <TicketDetailNavigation ticket={navigationTicket}
      currentHref={ticketDetailHref(navigationTicket, detailContext, project)}
      hasGoal={!fallbackTicket || Boolean(ticketPage.data.goal_ticket)} current="goal" />}
    {selected ? !sharedTicketHeading && backLink
      : from && <BackLink className="back-link" href={`#reports?${new URLSearchParams({ ...summaryScope, view: from })}`}>
        Back to Reports
      </BackLink>}
    {!showsDetail && !fallbackTicket && <div className={`page-heading${!allLabel && !selected && !from ? ' goal-list-heading' : ''}`}>
      <h1 id="reports" ref={listHeading} tabIndex={selected ? undefined : -1}>{allLabel && !order ? 'Goals by risk' : 'Goals'}</h1>
    </div>}
    <ResourceStatus resource={list} label="goals" />
    <ResourceStatus resource={detailRead} label="goal" />
    {!showsDetail && !(showsList && readRecent && !separateRecent) && <ResourceStatus resource={activity} label="goal activity" />}
    {unavailable && <p className="section-message" role="status">This goal is unavailable in the selected view.</p>}
    {showsDetail && <GoalDetail key={detail.goal_id} goal={detail} projectName={projectName(detail.project)} path={path}
      revision={revision} refreshing={page.pending} onChanged={page.retry}
      activity={activity} evidence={evidence} signedIn={signedIn} backLink={backLink} activityEvent={activityEvent}
      graph={graph} graphHref={graphHref} detailHref={detailHref} />}
    {fallbackTicket && <>
      <TicketDetailHeading ticket={ticket} backLink={backLink} titleId={`task-${ticket}`}
        title={fallbackTicket.title}>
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
      <ReportsLayout sidebar={allLabel && recentActivity
        ? <details className="report-recent"><summary>Recent goal activity</summary>{recentActivity}</details>
        : recentActivity}>
        {allLabel ? <ReportSearch label="Search goals by title or ID" query={query || ''}
          change={value => navigate(goalsHref(project, null, { ...route, query: value }), { replace: true, reveal: false })}
          count={[agent, filter !== 'open', risk, order].filter(Boolean).length}>
          <select aria-label="Goal health" value={risk}
            onChange={event => onFilter(goalsHref(project, null, { ...route, health: event.target.value }))}>
            <option value="">All health states</option>
            {Object.entries(goalHealthLabels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          {filters}
        </ReportSearch> : filters}
        {items.length > 0 ? <ul ref={listElement} className="goal-activity-list" role="list" aria-label="Goal outcomes">
          {items.map(goal => {
            const source = goal.goal_id ? goal.ticket : goal.key
            const href = source ? goalTicketHref(source, project, route) : goalsHref(project, goal.goal_id, route)
            return <GoalRow key={goal.goal_id || goal.key} goal={goal}
              projectName={project ? undefined : projectName(goal.project)}
              showCreated={order === 'created'} showState={filter === 'all'} showAssessmentNote
              href={href} onOpen={event => rememberGoal(event, source || goal.goal_id)} />
          })}
        </ul> : (activity.data || (!activity.pending && !activity.error)) && <p className="section-message" role="status">
          {search || risk ? 'No matching goals. Try another title or change filters.' : filter === 'all' ? 'No goals in the selected projects.' : `No ${goalStates[filter].toLowerCase()} goals in the selected projects.`}
        </p>}
      </ReportsLayout>
    )}
  </section>
}
