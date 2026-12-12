import React, { useState } from 'react'
import { BoardLink, useContentTitle } from './BoardNavigation.jsx'
import { sharedAsksView } from './boardRoutes.js'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { LoadMore, ResourceStatus, TaskLink, TaskPriority, eventHref, notificationLogFilters, ownerHref, profileName, useSignInHref, taskHref } from './shared.jsx'
import NotificationLog from './NotificationLog.jsx'
import { GoalDeadline } from './DriGoal.jsx'
import GoalOccurrences from './GoalOccurrences.jsx'
import { WorkflowPrompt } from './FieldGuidance.jsx'
import { Markdown } from './Markdown.jsx'
import { TaskRows } from './WorkRow.jsx'
import { ReportTime } from './ReportTime.jsx'
import RequestKind from './RequestKind.jsx'
import { projectFilters, projectHref } from './projectScope.js'
import { AppDeliveryHistory } from './DeliveryViews.jsx'
import { wakeDiagnosticsHref } from './deliveryRoutes.js'
import UnifiedInbox, { FocusedInboxMessage } from './UnifiedInbox.jsx'
import SharedAsks from './SharedAsks.jsx'

const readinessEventLabels = {
  merged: 'Merge recorded',
  deferred: 'Deferral recorded',
  completed: 'Completion recorded',
}

function InboxReadiness({ item }) {
  return (
    <li className="event-row">
      <p className="event-ticket"><TaskLink reference={item.key} id={item.id} title={item.title} /></p>
      <p>Check whether this task can move to Ready.</p>
      <p>{item.criteria}</p>
      <p className="event-meta">
        <TaskLink reference={item.source_key} id={item.source_id} title={item.source_title} />
        <BoardLink href={eventHref(item.event_id)}>{readinessEventLabels[item.event_kind] || 'Dependency updated'}</BoardLink>
      </p>
    </li>
  )
}

const workLabels = {
  ready: 'Ready to start',
  review: 'Independent review',
  report: 'Collect a worker report',
  goal_review: 'Goal review due',
  goal_timed: 'Goal reminder due',
  in_progress: 'Continue work in progress',
  shared_ready: 'Unassigned Ready work',
}

function InboxWork({ items, project }) {
  if (items.length === 0) return null
  return (
    <ul className="event-list" aria-label="Next actionable work" role="list">
      {items.map(item => (
        <li className="event-row" key={item.kind}>
          <p className="event-ticket"><TaskLink id={item.id} reference={item.key} title={item.title} /></p>
          <p className="event-meta">
            {item.kind === 'ready' && item.feedback_event
              ? <BoardLink href={projectHref(eventHref(item.feedback_event), project)}>Feedback received</BoardLink>
              : <span>{workLabels[item.kind]}</span>}
            {item.priority && <TaskPriority priority={item.priority} short />}
          </p>
          {item.kind === 'ready' && item.feedback_event && item.feedback_previous_park_reason &&
            <p className="feedback-park-reason">Previously Parked · {item.feedback_previous_park_reason}</p>}
          {item.kind === 'goal_timed' && <p>After checking the reminder, open the goal, select Edit ticket, and choose Clear reminder.</p>}
        </li>
      ))}
    </ul>
  )
}

function InboxDatedGoals({ goals }) {
  if (goals.length === 0) return null
  return (
    <ul className="event-list" aria-label="Dated goals" role="list">
      {goals.map(goal => (
        <li className="event-row dri-goal" key={goal.ticket}>
          <p className="event-ticket"><TaskLink reference={goal.ticket} title={goal.summary} /></p>
          <p>Due <GoalDeadline deadline={goal.deadline} healthStatus={goal.health_status} /></p>
        </li>
      ))}
    </ul>
  )
}

function InboxStandingGoals({ goals, owner }) {
  if (goals.length === 0) return null
  return (
    <ul className="event-list" aria-label="Standing goals" role="list">
      {goals.map(goal => (
        <li className="event-row dri-goal" key={goal.project}>
          <p className="event-ticket"><BoardLink href={goal.ticket ? taskHref(goal.ticket) : ownerHref(owner, 'dri-standing-goal-title', goal.project)}>Standing goal</BoardLink></p>
          <p>{goal.summary}</p>
        </li>
      ))}
    </ul>
  )
}

function AgentInboxWork({ revision, owner, project, onChanged }) {
  const [openingRevision, setOpeningRevision] = useState(revision)
  const [followUp, setFollowUp] = useState(null)
  // Finish the opening read before a revision refresh can consume and discard its cue.
  const work = useResource(queryPath('/notifications/work', { ...projectFilters(project), refresh_guidance: 'true' }),
    openingRevision ?? revision)
  if (openingRevision !== null && !work.pending) setOpeningRevision(null)
  const notice = work.data?.inbox_refresh
  const prompt = work.data?.inbox_follow_up?.prompt
  if (notice && (followUp?.notice !== notice || followUp?.prompt !== prompt)) {
    // Ordinary reads omit the cue. A new daily cue replaces the previous one.
    setFollowUp({ notice, prompt })
  }
  const readiness = useLoadedPages('/notifications/inbox', { ...projectFilters(project), view: 'updates' }, revision)
  const datedGoals = work.data?.dated_goals || []
  const standingGoals = work.data?.standing_goals || []
  const occurrences = [
    ...(work.data?.goal_occurrences || []),
    ...(work.data?.goal_runs || []).map(run => ({
      ...run, kind: run.action, goal_follow_up_guidance: run.goal_follow_up_guidance ?? work.data.goal_follow_up_guidance,
    })),
  ]
  const reviewTickets = new Set(occurrences.filter(item => item.kind === 'review').map(item => item.ticket))
  const actionable = (work.data?.items || [])
    .map(item => item.cue_kind === 'goal_timed' ? { ...item, kind: item.cue_kind } : item)
    .filter(item => Object.hasOwn(workLabels, item.kind) && (item.kind !== 'goal_review' || !reviewTickets.has(item.key)))
  const readinessItems = readiness.data?.items.filter(row => row.kind === 'readiness') || []

  return <>
    {work.error?.status !== 404 && <ResourceStatus resource={work} label="next actionable work" />}
    <InboxWork items={actionable} project={project} />
    {work.data?.goal_review_prompt && !reviewTickets.size && <>
      <h3>Goal review</h3>
      <Markdown text={work.data.goal_review_prompt.prompt} />
    </>}
    <WorkflowPrompt entry={work.data?.workflow_prompt} />
    {followUp && <>
      <p className="section-message">{followUp.notice}</p>
      <Markdown text={followUp.prompt} />
    </>}
    {readinessItems.length > 0 && <ul className="event-list" aria-label="Ready checks" role="list">
      {readinessItems.map(row => <InboxReadiness key={row.id} item={row.item} />)}
    </ul>}
    <LoadMore page={readiness} label="ready checks" />
    <GoalOccurrences key={`${owner}:${project || 'all'}`} items={occurrences} onChanged={onChanged} showTicket />
    <InboxDatedGoals goals={datedGoals} />
    <InboxStandingGoals goals={standingGoals} owner={owner} />
    {work.data?.standing_goal_guidance && <p className="section-message">{work.data.standing_goal_guidance}</p>}
    <ReviewRequests revision={revision} project={project} />
  </>
}

function ReviewRequests({ revision, project }) {
  const page = useLoadedPages('/notifications/needs-you', { ...projectFilters(project), kind: 'review' }, revision)
  const reviews = page.data?.items
  if ((!page.error && !reviews?.length) || page.error?.status === 404) return null
  return (
    <section aria-labelledby="review-requests-title">
      <h3 className="notification-subhead" id="review-requests-title">Review requests</h3>
      <ResourceStatus resource={page} label="your review requests" />
      {reviews?.length > 0 && (
        <ul className="event-list" aria-label="Review requests for you" role="list">
          {reviews.map(item => (
            <li className="event-row" key={item.id}>
              <p className="event-ticket"><TaskLink reference={item.ticket} title={item.title} /></p>
              <p className="event-meta">
                <RequestKind kind="review" />
                {item.asked_at && <ReportTime at={item.asked_at} linked />}
                <span>{profileName(item.requester, item.requester_profile)}</span>
              </p>
            </li>
          ))}
        </ul>
      )}
      <LoadMore page={page} label="review requests" />
    </section>
  )
}

function TaskReminders({ revision, project }) {
  const reminders = useLoadedPages('/notifications/task-reminders', projectFilters(project), revision)
  const items = reminders.data?.items
  if (!items?.length && !reminders.error) {
    return reminders.pending && !reminders.data
      ? <span className="visually-hidden" role="status">Loading task reminders…</span>
      : null
  }
  return (
    <section className="feed-section" aria-labelledby="reminders-title">
      <h2 id="reminders-title">Task reminders</h2>
      <ResourceStatus resource={reminders} label="task reminders" />
      <TaskRows items={items} label="Tasks to review" />
      <LoadMore page={reminders} label="task reminders" />
    </section>
  )
}

function notificationView(fragment) {
  const [route, query] = fragment.split('?', 2)
  const params = new URLSearchParams(query)
  if (params.get('view') === sharedAsksView) return { kind: 'shared', params }
  const inbox = route === 'notifications' || route === 'inbox'
  if (inbox && params.get('delivery-view') === 'history') {
    return { kind: 'history', params, recipient: params.get('recipient')?.trim().slice(0, 160) || undefined }
  }
  const logFilters = notificationLogFilters(fragment)
  if (logFilters) return { kind: 'log', params, logFilters }
  const message = params.get('inbox-event')
  if (inbox && /^[1-9]\d{0,18}$/.test(message || '')) return { kind: 'message', params, message }
  return { kind: 'inbox', params, legacyQuestions: route === 'notifications-needs-me' }
}

function PersonalNotifications({ revision, actor, teamAsks, onChanged, view, project, projects }) {
  const { params, recipient, logFilters, message } = view
  if (view.kind === 'history') return <>
    <AppDeliveryHistory project={project} recipient={recipient} revision={revision} />
    <BoardLink href={wakeDiagnosticsHref(project || 'all', recipient)}>Wake diagnostics</BoardLink>
  </>
  if (logFilters) return <>
    <BoardLink href={projectHref('#activity?action=wake', project || 'all')}>Wake activity</BoardLink>
    <NotificationLog project={project} state={logFilters.state} kind={logFilters.kind} agent={logFilters.agent}
      allProjects={logFilters.allProjects} projects={projects} revision={revision} />
  </>
  if (view.kind === 'message') return <FocusedInboxMessage key={`${project || 'all'}:${message}`} eventId={message}
    revision={revision} project={project} onChanged={onChanged} />

  return <>
    <UnifiedInbox key={project || 'all'} params={params} legacyQuestions={view.legacyQuestions}
      revision={revision} project={project} onChanged={onChanged} allowQuestionReply={actor?.kind === 'human'}
      teamAsks={teamAsks} />
    {actor?.kind === 'agent' && <AgentInboxWork key={`${actor.id}:${project || 'all'}`}
      revision={revision} owner={actor.id} project={project} onChanged={onChanged} />}
    <TaskReminders revision={revision} project={project} />
  </>
}

export default function Notifications({ session, verified, revision, onChanged, fragment = 'notifications', project, projects }) {
  const view = notificationView(fragment)
  const { params } = view
  const shared = view.kind === 'shared'
  const teamAsks = session.data?.capabilities?.team_asks === true
  const yourQuestions = teamAsks ? '#inbox?type=question&audience=own' : '#inbox?type=question'
  const viewLink = projectHref(shared ? yourQuestions : `#inbox?view=${sharedAsksView}`, project || 'all')
  const actor = session.data?.actor
  const deliveryRead = view.kind === 'history' || view.kind === 'log'
  const portalDelivery = actor?.kind === 'portal' && deliveryRead
  const portalTeam = !shared && !deliveryRead && actor?.kind === 'portal' && teamAsks
    && params.get('type') === 'question' && params.get('audience') === 'team'
  const heading = shared ? 'All asks' : deliveryRead ? 'Delivery history' : portalTeam ? 'Team asks' : 'Inbox'
  const identity = actor?.id ?? actor?.name
  useContentTitle(heading === 'Inbox' ? null : heading)
  const login = useSignInHref(`#${fragment}`)
  const sessionFailed = session.error && session.error.status !== 401
  return (
    <>
      <div className="page-heading">
        <h1 id="notifications">{heading}</h1>
        {verified && <BoardLink href={viewLink}>{shared ? 'Your questions' : 'All asks'}</BoardLink>}
      </div>
      {(session.pending || (!verified && sessionFailed)) && <ResourceStatus resource={session} label="your session" />}
      {(verified || portalDelivery) && (shared
        ? <SharedAsks key={JSON.stringify([identity, project])} project={project} revision={revision} />
        : <PersonalNotifications key={identity} revision={revision} actor={actor} teamAsks={teamAsks} onChanged={onChanged}
          view={view} project={project} projects={projects} />)}
      {portalTeam && !verified && <UnifiedInbox key={`portal:${project || 'all'}`} params={params} portalTeam
        teamAsks revision={revision} project={project} onChanged={onChanged} />}
      {!verified && !portalDelivery && !portalTeam && !session.pending && !sessionFailed && (
        <p className="section-message">
          {session.data?.sign_in_available || session.error?.status === 401
            ? <a href={login}>{shared ? 'Sign in with Raft to view all asks' : 'Sign in with Raft to view your inbox'}</a>
            : shared ? 'Viewing shared asks requires a verified Raft account.' : 'Inbox requires a verified Raft account.'}
        </p>
      )}
    </>
  )
}
