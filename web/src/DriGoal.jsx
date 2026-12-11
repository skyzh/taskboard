import React, { useId, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { queryPath, request } from './data.js'
import { FieldHelp, useFieldGuidance } from './FieldGuidance.jsx'
import { goalTicketHref } from './projectScope.js'
import { goalHealthLabels, pendingDoneExplanation, taskHref, TaskLink } from './shared.jsx'
import { useReportDay } from './ReportTime.jsx'
import { formatCalendarDate } from './timeZone.js'

export function goalReviewOnlyAdvisory(result) {
  return result?.feedback?.find(item => item.level === 'advisory' && item.code === 'GOAL_REVIEW_ONLY_GUIDANCE')?.message || ''
}

export function GoalDueDate({ deadline }) {
  return <time dateTime={deadline}>Due {formatCalendarDate(deadline)}</time>
}

export function GoalDeadline({ deadline, finished = false, healthStatus, summary = false }) {
  const today = useReportDay()
  if (!deadline) return null
  const pendingDone = !finished && healthStatus === 'pending_done'
  const overdue = !finished && !pendingDone && deadline < today
  return (
    <>
      <span className={overdue ? 'goal-deadline is-overdue' : 'goal-deadline'}>
        {summary ? <GoalDueDate deadline={deadline} /> : <time dateTime={deadline}>{deadline}</time>}
        {pendingDone && <strong data-status="pending_done">{goalHealthLabels.pending_done}</strong>}
        {overdue && <strong>Overdue</strong>}
      </span>
      {pendingDone && <> {pendingDoneExplanation}</>}
    </>
  )
}

export function GoalForm({ goal, project, mode, explicitStanding = false, onCancel, onSaved }) {
  const standing = mode === 'standing-goal'
  const ticketsHelp = useId()
  const titleHelpId = useId()
  const scheduleHelpId = titleHelpId + '-schedule'
  const [summary, setSummary] = useState(goal?.summary || '')
  const [deadline, setDeadline] = useState(goal?.deadline || '')
  const savedTickets = (goal?.tickets || []).map(ticket => ticket.key).join(', ')
  const [tickets, setTickets] = useState(savedTickets)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const [keepExploring, setKeepExploring] = useState(Boolean(goal?.keep_exploring))
  const [criterion, setCriterion] = useState(goal?.stopping_criterion || '')
  const [reviewOnly, setReviewOnly] = useState(false)
  const legacyExploration = !goal?.work_setup

  const { data: fieldGuidance } = useFieldGuidance(project)
  const goalField = {
    guidance: fieldGuidance?.fields?.title?.guidance,
    format: 'Plain text. Markdown and Mermaid are displayed as written.',
  }

  async function save(value) {
    if (saving) return
    setSaving(true)
    setError(null)
    try {
      const path = `/profile/${mode}`
      const body = standing ? { summary: value?.summary ?? null } : { goal: value }
      if (standing && explicitStanding) {
        if (goal) body.ticket = goal.ticket
        else body.create = true
      }
      if (value && legacyExploration) {
        const settings = standing ? body : body.goal
        settings.keep_exploring = keepExploring
        if (keepExploring) settings.stopping_criterion = criterion
        else if (!goal) body.work_setup = { advance_mode: reviewOnly ? null : 'with_review' }
      }
      if (mode === 'milestone' && goal) body.previous = goal.summary
      const result = await request(queryPath(path, { project }), { method: 'PATCH', body })
      onSaved(goalReviewOnlyAdvisory(result), !value)
    } catch (failure) {
      setError(failure.message)
    } finally {
      setSaving(false)
    }
  }

  function submit(event) {
    event.preventDefault()
    const references = tickets.split(',').map(ticket => ticket.trim()).filter(Boolean)
    save({ summary, deadline, tickets: references })
  }

  const edited = summary !== (goal?.summary || '') || deadline !== (goal?.deadline || '') ||
    tickets !== savedTickets || keepExploring !== Boolean(goal?.keep_exploring) ||
    criterion !== (goal?.stopping_criterion || '') || (!goal && reviewOnly)
  return (
    <form className="profile-form dri-goal-form" onSubmit={submit} data-reload-blocked={edited || saving}>
      <label>{standing ? 'Standing goal' : 'Milestone name'}<input value={summary} required disabled={saving}
        aria-describedby={titleHelpId} autoFocus={standing && explicitStanding}
        onChange={event => setSummary(event.target.value)} /></label>
      <FieldHelp field={goalField} id={titleHelpId} />
      {legacyExploration ? <>
        <label className={!goal || (standing && explicitStanding) ? 'goal-exploration-toggle' : undefined}>
          <input type="checkbox" checked={keepExploring} disabled={saving}
            onChange={event => setKeepExploring(event.target.checked)} /> When Inbox is clear, keep exploring
        </label>
        {!goal && !keepExploring && <>
          <label>Goal schedule
            <select value={reviewOnly ? 'review' : 'advance'} disabled={saving} aria-describedby={scheduleHelpId}
              onChange={event => setReviewOnly(event.target.value === 'review')}>
              <option value="advance">Advance and Review</option>
              <option value="review">Review only</option>
            </select>
          </label>
          <p id={scheduleHelpId} className="section-message">
            {reviewOnly ? 'The Goal owner reviews. For a shared outcome, assign linked tickets to contributors.'
              : 'The Goal owner advances and reviews in the same scheduled run.'}
            {' '}Set the Review time with the signed CLI or API after saving.
          </p>
        </>}
        {keepExploring && <label>Stop when <input value={criterion} maxLength={500} disabled={saving}
          required={!standing} placeholder={standing ? 'Optional stopping criterion' : undefined}
          onChange={event => setCriterion(event.target.value)} /></label>}
      </> : <p className="section-message">
        {goal.ticket ? <BoardLink href={goalTicketHref(goal.ticket, project)}>View schedule on the Goal</BoardLink>
          : 'Use the signed CLI or API to change the schedule.'}
      </p>}
      {!standing && <>
        <label>Deadline<input type="date" value={deadline} required disabled={saving}
          onChange={event => setDeadline(event.target.value)} /></label>
        <label>Related task IDs<input value={tickets} maxLength={1200} disabled={saving} aria-describedby={ticketsHelp}
          onChange={event => setTickets(event.target.value)} /></label>
        <p id={ticketsHelp} className="section-message">Enter IDs of tasks you own in this project, separated by commas.</p>
      </>}
      <div className="dri-goal-actions">
        <button disabled={saving}>{saving ? 'Saving…' : 'Save goal'}</button>
        <button type="button" onClick={onCancel} disabled={saving}>Cancel</button>
        {goal && <button type="button" onClick={() => save(null)} disabled={saving}>
          {standing && explicitStanding ? 'Retire goal' : 'Clear goal'}
        </button>}
      </div>
      {error && <p role="alert">{error}</p>}
    </form>
  )
}

function ExplorationSummary({ goal, showDaily }) {
  const setup = goal.work_setup
  if (setup && setup.advance_mode !== 'idle') {
    return <p className="section-message">{setup.advance_mode ? 'Advance and Review.' : 'Review only.'}</p>
  }
  if (goal.keep_exploring || setup?.advance_mode === 'idle') {
    return <p className="section-message">
      When Inbox is clear, keep exploring.{goal.stopping_criterion && <> Stop when {goal.stopping_criterion}</>}
    </p>
  }
  return showDaily && <p className="section-message">Explore once per day.</p>
}

function GoalDetails({ goal }) {
  return (
    <>
      <p className="section-message">Deadline <GoalDeadline deadline={goal.deadline} healthStatus={goal.health_status} /></p>
      <ExplorationSummary goal={goal} showDaily />
      {goal.tickets.length > 0 && (
        <ul className="context-list" aria-label="Related tasks">
          {goal.tickets.map(ticket => <li key={ticket.id}><TaskLink id={ticket.id} reference={ticket.key} title={ticket.title} /></li>)}
        </ul>
      )}
    </>
  )
}

export default function DriGoal({ goal, project, standing = false, editable, onChanged, headingId, heading: Heading = 'h2' }) {
  const [editing, setEditing] = useState(false)
  const [advisory, setAdvisory] = useState('')
  const heading = headingId || (standing ? 'dri-standing-goal-title' : 'dri-goal-title')
  const label = standing ? 'Standing goal' : 'Original dated goal'

  function saved(message) {
    setEditing(false)
    setAdvisory(message)
    onChanged()
  }

  return (
    <section className="dri-goal" aria-labelledby={heading}>
      <div className="dri-goal-actions">
        <Heading id={heading} tabIndex={-1}>{label}</Heading>
        {editable && !editing && (
          <button type="button" onClick={() => setEditing(true)} aria-label={`${goal ? 'Edit' : 'Set'} ${label.toLowerCase()}`}>
            {goal ? 'Edit goal' : 'Set goal'}
          </button>
        )}
      </div>
      {goal ? (
        <>
          <p>{standing && goal.ticket ? <BoardLink href={taskHref(goal.ticket)}>{goal.summary}</BoardLink> : goal.summary}</p>
          {standing ? <ExplorationSummary goal={goal} /> : <GoalDetails goal={goal} />}
        </>
      ) : <p className="section-message">No goal set.</p>}
      {advisory && <p className="section-message" role="status">{advisory}</p>}
      {editable && editing && <GoalForm goal={goal} project={project} mode={standing ? 'standing-goal' : 'goal'} onCancel={() => setEditing(false)} onSaved={saved} />}
    </section>
  )
}

export function DriMilestones({ milestones, project, editable, onChanged,
  headingId = 'dri-milestones-title', heading: Heading = 'h2', itemHeading: ItemHeading = 'h3' }) {
  const [editing, setEditing] = useState(null)
  const [advisory, setAdvisory] = useState('')

  function saved(message) {
    setEditing(null)
    setAdvisory(message)
    onChanged()
  }

  const form = goal => <GoalForm goal={goal} project={project} mode="milestone"
    onCancel={() => setEditing(null)} onSaved={saved} />

  return (
    <section className="dri-goal" aria-labelledby={headingId}>
      <div className="dri-goal-actions">
        <Heading id={headingId} tabIndex={-1}>Dated milestones</Heading>
        {editable && editing === null && <button type="button" onClick={() => setEditing('')}>Add milestone</button>}
      </div>
      {advisory && <p className="section-message" role="status">{advisory}</p>}
      {milestones.map(goal => (
        <div className="dri-milestone" key={goal.ticket || goal.summary}>
          <div className="dri-goal-actions">
            <ItemHeading>{goal.ticket ? <BoardLink href={taskHref(goal.ticket)}>{goal.summary}</BoardLink> : goal.summary}</ItemHeading>
            {editable && editing === null && (
              <button type="button" aria-label={`Edit ${goal.summary}`} onClick={() => setEditing(goal.summary)}>Edit</button>
            )}
          </div>
          <GoalDetails goal={goal} />
          {editing === goal.summary && form(goal)}
        </div>
      ))}
      {editing === '' && form(null)}
    </section>
  )
}
