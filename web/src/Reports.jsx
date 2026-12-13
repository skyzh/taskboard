import React, { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { BoardLink, NavigationLabel, NavigationLink } from './BoardNavigation.jsx'
import { queryPath, request, useLoadedPages, useResource } from './data.js'
import { attentionTicketHref, decisionTicketHref, inboxItemHref } from './InboxReceiptActions.jsx'
import {
  ActivityMark, AssigneeAvatar, DriWorkStatus, EvidenceLinks, HiddenPeerRequests, LoadMore, ResourceStatus,
  RetainedReadStatus, useSectionRetry, Status, taskState, TaskLink, WorkerResult, eventHref, ownerHref, profileName, taskHref, taskLabel,
} from './shared.jsx'
import './reports.css'
import { goalsHref, goalTicketHref, projectFilters, projectHref } from './projectScope.js'

import { TaskRows } from './WorkRow.jsx'
import { groupOutcomes } from './Overview.jsx'
import { ReportTime } from './ReportTime.jsx'
import GoalRow from './GoalRow.jsx'
import ReportsLayout from './ReportsLayout.jsx'
import { RequestParticipant } from './RequestMetadata.jsx'
import RequestKind from './RequestKind.jsx'
import PriorityCue from './PriorityCue.jsx'
import ReportPresence from './ReportPresence.jsx'
import { GoalDeadline } from './DriGoal.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { useTimeZone } from './timeZone.js'
import { briefSourceText } from './workCopy.js'
import QueuedAsks from './QueuedAsks.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import { WatchDeliveryButtons, ticketWatchMode, WatchIconButton } from './TicketWatchControl.jsx'
import { DemoUnavailable } from './DemoControl.jsx'
import { ownerWorkSections } from './TicketStateSection.jsx'

export function OwnerWorkLinks({ owner, counts, project, summary = false, publicPreview = false }) {
  return ownerWorkSections.filter(({ state }) =>
    counts?.[state] !== 0 && (!summary || state === 'human_review' || state === 'ready')
  ).map(({ state, id, title }) => {
    const label = <>{title}{counts?.[state] != null && <> <strong>{counts[state]}</strong></>}</>
    return publicPreview ? <DemoUnavailable key={id}>{label}</DemoUnavailable>
      : <BoardLink key={id} href={ownerHref(owner, id, project)}>{label}</BoardLink>
  })
}

function PendingReport({ report }) {
  const label = `W-${report.run_id}`
  return (
    <li className="pending-report">
      <div className="outcome-title">
        <TaskLink reference={report.task_key} id={report.task_id} title={report.task_title} />
      </div>
      <p className="pending-report-meta">
        <span>{profileName(report.worker, report.worker_profile)}</span>
        {report.event_id ? <BoardLink href={eventHref(report.event_id)} aria-label={`Open worker report ${label}`}>{label}</BoardLink> : <span>{label}</span>}
        <WorkerResult result={report.result} />
        {report.reported_at && <span>Reported <ReportTime at={report.reported_at} /></span>}
      </p>
      {(report.report || report.links?.length > 0) && (
        <details className="report-details">
          <summary aria-label={`Worker report and evidence for ${label}`}>Worker report and evidence</summary>
          {report.report && <Markdown text={report.report} />}
          <EvidenceLinks links={report.links} />
        </details>
      )}
    </li>
  )
}

export function PendingReports({ owner, name, initial, total, cursor, project, projectTitle, heading = true, reportFilters }) {
  const firstPage = useMemo(() => ({ items: initial, next_cursor: cursor }), [initial, cursor])
  const page = useLoadedPages('/reports/pending', { owner, ...(reportFilters || { project }) }, 0, { limit: 10, firstPage })
  const reports = new Map()
  for (const report of page.data?.items || initial) {
    if (!reports.has(report.run_id)) reports.set(report.run_id, report)
  }
  const visible = [...reports.values()]
  const showCount = cursor != null || visible.length < total
  const recipient = projectTitle ? `${name} in ${projectTitle}` : name
  const Heading = projectTitle ? 'h4' : 'h3'

  return (
    <div className="pending-reports">
      {heading && <Heading>Worker reports to review</Heading>}
      <ol className="report-list" aria-label={`Worker reports ${recipient} needs to review`} role="list">
        {visible.map(report => <PendingReport key={report.run_id} report={report} />)}
      </ol>
      {showCount && <p className="report-note" role="status">Showing {visible.length} of {total} worker reports.</p>}
      <ResourceStatus resource={page} label={`reports for ${recipient}`} />
      <LoadMore page={page} label={`reports for ${recipient}`} />
    </div>
  )
}

function DemoReportGoal({ goal }) {
  const { kind, summary, deadline, ticket, public_url: source, health_status: status } = goal
  const label = ticket == null ? summary : (
    <><span className="ticket-id">{taskLabel(ticket)}</span>{' '}<span>{summary}</span></>
  )
  const metadata = kind === 'standing' ? <span className="report-goal-kind">Standing goal</span>
    : deadline && <GoalDeadline deadline={deadline} finished={status === null} summary />
  return <li>
    {source ? <BoardLink href={source}>{label}</BoardLink>
      : <DemoUnavailable className="report-goal-text">{label}</DemoUnavailable>}
    {metadata && <div className="report-goal-health">{metadata}</div>}
  </li>
}

function ReportGoals({ goals, owner, goalScope, from, goalsLink, publicPreview, target, highlighted, heading: Heading }) {
  const Panel = publicPreview ? 'details' : 'div'
  const route = { agent: owner, from }
  const RowHeading = Heading === 'h3' ? 'h4' : 'h5'
  return (
    <Panel className="report-owner-section report-goals-panel"
      id={target} data-tour-current={highlighted || undefined}>
      {publicPreview ? <summary>Goals</summary> : (
        <div className="report-goals-heading">
          <Heading>Goals</Heading>
          <BoardLink href={goalsLink}>View goals</BoardLink>
        </div>
      )}
      <ul className="report-goals" role="list">
        {publicPreview ? goals.map(goal => <DemoReportGoal key={goal.ticket || goal.kind + ':' + goal.summary} goal={goal} />)
          : goals.map(goal => <GoalRow key={goal.goal_id || goal.ticket} goal={goal} summary heading={RowHeading}
            href={goal.ticket ? goalTicketHref(goal.ticket, goalScope, route) : goalsHref(goalScope, goal.goal_id, route)} />)}
      </ul>
    </Panel>
  )
}

function ReportActivityTime({ event, label }) {
  const { formatTimestamp } = useTimeZone()
  return (
    <BoardLink href={eventHref(event.id)} aria-label={`${label}, ${formatTimestamp(event.at)}`}>
      <ReportTime at={event.at} linked />
    </BoardLink>
  )
}

function ReportOutcome({ event, publicPreview }) {
  const choice = briefSourceText(event.context?.choice)
  return (
    <li className="report-outcome" id={`event-${event.id}-outcome`} tabIndex={-1}>
      <ActivityMark event={event} />
      <div className="report-outcome-title">
        <TaskLink reference={event.task_key} id={event.task_id} title={event.task_title}
          publicHref={publicPreview ? event.public_url || null : undefined} />
        {choice && <> · <MarkdownInline text={choice} links={!publicPreview} /></>}
      </div>
      {publicPreview
        ? <ReportTime at={event.at} linked />
        : <ReportActivityTime event={event} label={`Open outcome for ${taskLabel(event.task_id, event.task_key)}`} />}
    </li>
  )
}

function ReportUnwatch({ path, name, inProgress, onUnwatched }) {
  const [saving, setSaving] = useState(false)
  const [failure, setFailure] = useState(null)
  const restoreFocus = useRef(null)

  useLayoutEffect(() => () => restoreFocus.current?.(), [])

  async function unwatch(event) {
    if (saving) return
    const button = event.currentTarget
    setSaving(true)
    try {
      await request(path, { body: { watch: false } })
    } catch (error) {
      setFailure(error.message)
      setSaving(false)
      return
    }
    // Keep the existing feedback until the refreshed list removes this control.
    restoreFocus.current = onUnwatched(button, name)
  }

  return <div className="report-unwatch">
    <DriWorkStatus inProgress={inProgress} compact />
    <WatchIconButton name={name} watching busy={saving} onClick={unwatch} />
    {failure && <p role="alert">{failure}</p>}
  </div>
}

function WatchedWorkDelivery({ task, onWatchChanged }) {
  const label = taskLabel(task.id, task.key)
  const number = encodeURIComponent(task.key ?? task.id)
  const ticketMode = ticketWatchMode({ watch_mode: task.watch_mode, watching: true })
  const goalMode = ticketWatchMode({ watch_mode: task.goal_watch_mode, watching: false })
  const separate = Boolean(task.goal_kind && task.goal_watch_mode != null)
  const ticketLabel = separate ? `Ticket ${label}` : label
  const goalLabel = `Goal ${label}`
  return <div className="report-watch-delivery">
    {ticketMode !== 'off' && <div className="report-watch-scope">
      {separate && <span aria-hidden="true">Ticket</span>}
      <WatchDeliveryButtons path={`/tasks/${number}/watch`} reference={ticketLabel} mode={ticketMode}
        onChanged={(mode, control) => onWatchChanged(control, ticketLabel, mode)} />
    </div>}
    {goalMode !== 'off' && <div className="report-watch-scope">
      <span aria-hidden="true">Goal</span>
      <WatchDeliveryButtons path={`/goals/${number}/watch`} reference={goalLabel} mode={goalMode}
        onChanged={(mode, control) => onWatchChanged(control, goalLabel, mode)} />
    </div>}
  </div>
}

function WatchedTickets({ owner, name, project, initial, revision, projectNames, hideRequests, onWatchChanged }) {
  const filters = { owner, ...(project ? { project } : { scope: 'all' }), ...(hideRequests && { hide_requests: true }) }
  const page = useLoadedPages('/reports/watched-tickets', filters, revision, { limit: 10, firstPage: initial })
  const tasks = page.data?.items || initial.items
  return (
    <div className="report-owner-section report-owner-watched">
      <h3>Watched work</h3>
      <TaskRows items={tasks} owner={false} label={`Watched work for ${name}`} report="summary"
        revision={revision} projectNames={projectNames}
        rowHref={task => task.goal_kind && task.key && task.goal_watch_mode !== 'off'
          ? goalTicketHref(task.key, project) : undefined}
        rowActions={onWatchChanged && (task => <WatchedWorkDelivery task={task} onWatchChanged={onWatchChanged} />)} />
      <ResourceStatus resource={page} label={`watched work for ${name}`} />
      <LoadMore page={page} label={`watched work for ${name}`} />
    </div>
  )
}

function ownerQueueHref(owner, project) {
  return `#${new URLSearchParams({
    ...(project ? { project } : { scope: 'all' }),
    section: 'queue-heading', owner,
  })}`
}

function compareSummaryGoals(left, right) {
  if (left.kind === 'standing') return right.kind === 'standing' ? 0 : -1
  if (right.kind === 'standing') return 1
  if (!left.deadline) return right.deadline ? 1 : 0
  if (!right.deadline) return -1
  return left.deadline.localeCompare(right.deadline)
}

function teamRank(task) {
  if (task.state === 'in_progress') return 0
  if (task.summary_needs_decision || ['waiting', 'human_review'].includes(task.state)) return 1
  return 2
}

function ownerRank(entry) {
  return Math.min(3, ...(entry.tasks || []).map(teamRank))
}

function OwnerDetails({ compact, name, children }) {
  return compact ? <details className="team-details">
    <summary>More about {name}</summary>
    {children}
  </details> : children
}

export function AssigneeReport({ entry, compact, revision, project, projectTitle, publicPreview = false, tourTargets = {}, activeTarget,
  projectNames, reportFilters, onWatchChanged }) {
  const { owner, profile, tasks = [], task_count: taskCount, watching_person: watchingPerson,
    watched_tickets: watchedTickets } = entry
  const name = owner ? profileName(owner, profile) : 'Unassigned'
  const outcomes = groupOutcomes(entry.recent_outcomes || [])
  const progressCount = entry.task_counts?.in_progress
  const inProgress = progressCount == null ? tasks.some(task => task.state === 'in_progress') : progressCount > 0
  const canUnwatch = Boolean(onWatchChanged && owner && watchingPerson === true)
  const waitingCount = (entry.task_counts?.waiting ?? 0) + (entry.task_counts?.human_review ?? 0)
  const workCounts = [
    progressCount > 0 && `${progressCount} in progress`,
    waitingCount > 0 && `${waitingCount} waiting`,
  ].filter(Boolean).join(' · ')
  const previewTasks = (compact ? [...tasks].sort((a, b) => teamRank(a) - teamRank(b)) : tasks).slice(0, 3)
  const current = compact && previewTasks[0]
  const secondary = compact ? previewTasks.slice(1) : previewTasks
  const moreTasks = (taskCount ?? tasks.length) - previewTasks.length
  const WorkSections = watchingPerson == null ? React.Fragment : 'div'
  const workSectionProps = watchingPerson == null ? {} : {
    className: 'report-watching-work',
    'data-shared-columns': Boolean(watchedTickets?.items.length && previewTasks.length) || undefined,
  }
  const goals = entry.goals || []
  const previewGoals = [...goals].sort(compareSummaryGoals).slice(0, 3)
  const moreGoals = goals.length - previewGoals.length
  const goalsLink = goalsHref(project, null, { agent: owner, from: reportFilters?.view })
  const OwnerHeading = projectTitle ? 'h3' : 'h2'
  const WorkHeading = projectTitle ? 'h4' : 'h3'
  const projectChoices = entry.projects || []
  const multipleProjects = projectChoices.length > 1
  const scope = projectNames ? 'all' : project
  const activityLink = projectHref(`#activity?${new URLSearchParams({ actor: owner, detail: 'all' })}`, scope)
  const ownerLinks = owner && watchingPerson !== false && (!publicPreview || entry.task_counts) && (
    <div className="owner-links">
      {moreTasks > 0 && !publicPreview && (
        <BoardLink href={ownerHref(owner, undefined, scope)}
          aria-label={`+${moreTasks} more ${moreTasks === 1 ? 'task' : 'tasks'} for ${name}`}>
          +{moreTasks} more {moreTasks === 1 ? 'task' : 'tasks'}
        </BoardLink>
      )}
      {moreGoals > 0 && !publicPreview && (
        <BoardLink href={goalsHref(project, null, { agent: owner, from: reportFilters?.view || 'active' })}
          aria-label={`+${moreGoals} more ${moreGoals === 1 ? 'goal' : 'goals'} for ${name}`}>
          +{moreGoals} more {moreGoals === 1 ? 'goal' : 'goals'}
        </BoardLink>
      )}
      <OwnerWorkLinks owner={owner} counts={entry.task_counts} project={scope} summary publicPreview={publicPreview} />
      {outcomes.size > 0 && (publicPreview ? <DemoUnavailable>All outcomes</DemoUnavailable>
        : <BoardLink href={ownerHref(owner, 'outcomes-title', scope)}>All outcomes</BoardLink>)}
      {publicPreview ? <DemoUnavailable>All tasks</DemoUnavailable> : <BoardLink href={ownerQueueHref(owner, project)}>All tasks</BoardLink>}
      {!publicPreview && <BoardLink href={activityLink} aria-label={`Activity by ${name}`}>Activity</BoardLink>}
    </div>
  )
  return (
    <li className="report-owner" data-team-row={compact || undefined}>
      <div className="report-owner-heading" id={tourTargets.owner}
        data-tour-current={tourTargets.owner === activeTarget && activeTarget ? true : undefined}>
        {owner && <AssigneeAvatar name={name} kind={profile?.kind} url={profile?.avatar_url} large />}
        <div>
          <div className={canUnwatch ? 'report-watching-name-line' : 'dri-name-line'}>
            <OwnerHeading>
              {!owner || (multipleProjects && (publicPreview || profile?.kind !== 'agent')) ? name : (
                <BoardLink href={publicPreview ? entry.public_url
                  : ownerHref(owner, undefined, scope)}>{name}</BoardLink>
              )}
              {!compact && profile?.short_role && <span className="report-short-role">{' · '}{profile.short_role}</span>}
              {current && <Status state={taskState(current)} />}
              {!compact && !canUnwatch && watchingPerson !== false && <DriWorkStatus inProgress={inProgress} compact />}
            </OwnerHeading>
            {canUnwatch && <ReportUnwatch name={name} inProgress={inProgress} onUnwatched={onWatchChanged}
              path={queryPath('/assignee/watch', { owner, ...(project ? { project } : { scope: 'all' }) })} />}
            {projectTitle && <span className="report-project-label">{projectTitle}</span>}
          </div>
          {current && <div className="team-task"><TaskLink id={current.id} reference={current.key} title={current.title} /></div>}
          {!compact && (workCounts || entry.last_activity) && (
            <p className="last-activity">
              {workCounts}
              {entry.last_activity && <>
                {workCounts && ' · '}Last activity {publicPreview ? <ReportTime at={entry.last_activity.at} />
                  : <ReportActivityTime event={entry.last_activity} label="Last activity" />}
              </>}
            </p>
          )}
        </div>
      </div>
      {compact && !current && <p className="last-activity">No current task shown</p>}
      <OwnerDetails compact={compact} name={name}>
        {compact && <div className="report-line">
          {profile?.short_role && <span>{profile.short_role}</span>}
          {workCounts && <span>{workCounts}</span>}
          {entry.last_activity && <ReportActivityTime event={entry.last_activity} label="Last activity" />}
        </div>}
        <WorkSections {...workSectionProps}>
          {watchedTickets?.items.length > 0 && (
            <WatchedTickets owner={owner} name={name} project={project} initial={watchedTickets}
              revision={revision} projectNames={projectNames} hideRequests={reportFilters?.hide_requests} onWatchChanged={onWatchChanged} />
          )}
          {secondary.length > 0 && (
            <div className="report-owner-section report-owner-current" id={tourTargets.current}
              data-tour-current={tourTargets.current === activeTarget && activeTarget ? true : undefined}>
              <TaskRows items={secondary} owner={false} label={`${compact ? 'Other' : 'Current'} work for ${name}`} report="summary" revision={revision}
                publicPreview={publicPreview} projectNames={projectNames} />
            </div>
          )}
        </WorkSections>
        {!publicPreview && entry.legacy_peer_waits?.length > 0 && (
          <div className="report-owner-section">
            <WorkHeading>Waiting on {name}</WorkHeading>
            <ul className="report-outcomes" aria-label={`Requests for ${name}`} role="list">
              {entry.legacy_peer_waits.map(wait => (
                <li className="ask-row" key={wait.id}>
                  <span>Request from {wait.requester}</span>
                  <ReportTime at={wait.at} />
                  <TaskLink reference={wait.task_key} id={wait.task_id} title={wait.task_title} />
                </li>
              ))}
            </ul>
          </div>
        )}
        {previewGoals.length > 0 && <ReportGoals goals={previewGoals} owner={owner}
          goalsLink={goalsLink} publicPreview={publicPreview}
          goalScope={project} from={reportFilters?.view}
          target={tourTargets.goals} heading={WorkHeading} highlighted={tourTargets.goals === activeTarget && Boolean(activeTarget)} />}
        {outcomes.size > 0 && (
          <div className="report-owner-section" id={tourTargets.outcomes} data-tour-current={tourTargets.outcomes === activeTarget && activeTarget ? true : undefined}>
            <WorkHeading>Recent outcomes</WorkHeading>
            <ol className="report-outcomes" aria-label={`Recent outcomes for ${name}`} role="list">
              {[...outcomes].map(([id, events]) => <ReportOutcome key={id} event={events[0]} publicPreview={publicPreview} />)}
            </ol>
          </div>
        )}
        {ownerLinks}
      </OwnerDetails>
    </li>
  )
}

export function AssigneeReportList({ entries, compact, label, revision, project, projectTitle, publicPreview,
  tourOwner, tourTargets, activeTarget, projectNames, reportFilters, onWatchChanged }) {
  if (!entries?.length) return null
  const ordered = compact ? [...entries].sort((a, b) => ownerRank(a) - ownerRank(b)) : entries
  return (
    <ol className="report-list" aria-label={label} role="list">
      {ordered.map(entry => (
        <AssigneeReport compact={compact} key={entry.owner} entry={entry} revision={revision} project={project} projectTitle={projectTitle}
          projectNames={projectNames} reportFilters={reportFilters} onWatchChanged={onWatchChanged}
          publicPreview={publicPreview} tourTargets={entry.owner === tourOwner ? tourTargets : undefined} activeTarget={activeTarget} />
      ))}
    </ol>
  )
}

export function ReportsHeading({ headingId, projectTitle, children, focusable, headingAside, headingRef, titleText }) {
  const Heading = projectTitle ? 'h2' : 'h1'
  const title = <Heading id={headingId} ref={headingRef} tabIndex={focusable ? -1 : undefined}>{projectTitle || titleText || 'Reports'}</Heading>
  return (
    <div className="reports-heading">
      <div className="page-heading">
        {headingAside ? <div className="reports-title">{title}{headingAside}</div> : title}
        <div className="report-controls">{children}</div>
      </div>
    </div>
  )
}

const projectLinkLabels = { raft: 'Raft', github: 'GitHub', stamp: 'Stamp' }

function ProjectLinks({ links }) {
  const supported = links?.filter(link => Object.hasOwn(projectLinkLabels, link.kind))
  if (!supported?.length) return null

  return (
    <nav className="report-project-links" aria-label="Project links">
      {supported.map(({ kind, url, name }) => (
        <NavigationLink key={kind} href={url} rel="noreferrer">
          <span className="report-project-mark" data-kind={kind} aria-hidden="true" />
          <NavigationLabel>{projectLinkLabels[kind]}{name && <> {name}</>}</NavigationLabel>
        </NavigationLink>
      ))}
    </nav>
  )
}

function needsYouHref(item, project) {
  const [kind, id] = /^(decision|request):([1-9]\d*)$/.exec(item.id)?.slice(1) ?? []
  if (!id || kind !== item.kind) return taskHref(item.ticket)
  return kind === 'decision'
    ? decisionTicketHref({ key: item.ticket, decision_request_id: id }, project)
    : attentionTicketHref(null, item.ticket, id, project || 'all')
}

export function useNeedsYou(project, revision, enabled = true, cacheScope) {
  return useLoadedPages(enabled ? '/notifications/needs-you' : null,
    project ? { project } : { scope: 'all' }, revision, { limit: 10, keepErrorWhilePending: true, cacheScope })
}

export function useReportQuestions(project, revision, enabled, cacheScope) {
  return useLoadedPages(enabled ? '/notifications/inbox' : null, {
    ...projectFilters(project), view: 'unified', type: 'question', state: 'active', count: 'true',
  }, revision, { limit: 3, keepErrorWhilePending: true, cacheScope })
}

function questionText({ kind, item }) {
  return kind === 'decision' ? item.note : item.reason
}

export function ReportRequests({ page, project, revision, teamAsks }) {
  const focus = useRef(null)
  const items = page.data?.items
  const inbox = teamAsks ? '#inbox?type=question&audience=own' : '#inbox?type=question'
  return <div className={teamAsks ? 'report-request-panels report-prompts' : 'report-prompts'} ref={focus} tabIndex={-1}>
    {items?.length && !page.error ? <details className="request-brief">
      <summary>
        <strong>Needs you · {page.data.actionable_count ?? items.length}</strong>
        <span><MarkdownInline text={questionText(items[0])} links={false} /></span>
        <span className="request-action">View {items.length === 1 ? 'request' : 'requests'}</span>
      </summary>
      <div className="reports-needs-you">
        <ul role="list">{items.map(row => {
          const { item, kind } = row
          return <li key={row.key}>
            <BoardLink href={inboxItemHref(row, project)}>
              <span className="needs-you-task"><MarkdownInline text={questionText(row)} links={false} /></span>
              <span className="needs-you-action">
                <RequestParticipant identity={kind === 'decision' ? item.requester || item.dri : item.sender}
                  profile={kind === 'decision' ? item.requester_profile || item.dri_profile : item.sender_profile} />
                <span className="ticket-id">{item.task_key || item.key}</span>
              </span>
            </BoardLink>
          </li>
        })}</ul>
        <BoardLink href={projectHref(inbox, project || 'all')}>View all in Inbox</BoardLink>
      </div>
    </details> : <ResourceStatus resource={page} label="work that needs you" />}
    {teamAsks && <TeamAsksSection project={project} revision={revision} returnFocus={focus} />}
  </div>
}

export function NeedsYou({ project, revision }) {
  const page = useNeedsYou(project, revision)
  return <NeedsYouSection page={page} project={project} />
}

function NeedsYouSection({ page, project, showQuestionsLink = false, otherProjectRequestCount = 0, returnFocus, teamAsks }) {
  const items = page.data?.items
  const error = page.error && page.error.status !== 404
  const visible = Boolean(items?.length || error || otherProjectRequestCount > 0)
  const loading = page.pending && !page.data
  const list = useRef(null)
  const { heading, retry } = useSectionRetry(page, returnFocus)
  const keyboardContinuation = useRef(null)
  useLayoutEffect(() => {
    const continuation = keyboardContinuation.current
    if (!continuation) return
    if (continuation.project !== project) {
      keyboardContinuation.current = null
      return
    }
    const nextLink = list.current?.children[continuation.index]?.firstElementChild
    if (!nextLink) return
    keyboardContinuation.current = null
    const { button } = continuation
    if (document.activeElement === button || (!button.isConnected && document.activeElement === document.body)) {
      nextLink.focus()
    }
  }, [items, project])
  if (!visible && !(showQuestionsLink && loading)) {
    return loading ? <span hidden data-section-loading="" /> : null
  }

  return (
    <section className="reports-needs-you" aria-labelledby="reports-needs-you-title">
      <div className="needs-you-heading">
        <h2 id="reports-needs-you-title" ref={heading} tabIndex={-1}>Needs you</h2>
        {showQuestionsLink && visible && <BoardLink href={teamAsks ? '#inbox?type=question&audience=own' : '#inbox?type=question'}>
          Your questions
        </BoardLink>}
      </div>
      {(loading || error) && <ResourceStatus resource={showQuestionsLink ? { ...page, retry } : page}
        label="work that needs you" />}
      {items?.length > 0 && (
        <ul ref={list} role="list">
          {items.map(item => (
            <li key={item.id}>
              <BoardLink href={needsYouHref(item, project)}>
                <span className="needs-you-task">
                  <span className="ticket-id">{item.ticket}</span> <MarkdownInline text={item.title} links={false} />
                </span>
                <span className="needs-you-action">
                  <RequestKind kind={item.intent || item.kind} hasChoices={item.has_choices} />
                  <PriorityCue priority={item.effective_priority} />
                  <RequestParticipant identity={item.requester} profile={item.requester_profile} />
                  {item.asked_at && <span className="needs-you-age"><ReportTime at={item.asked_at} linked /></span>}
                </span>
              </BoardLink>
            </li>
          ))}
        </ul>
      )}
      <LoadMore page={page} label="items that need you" onActivate={event => {
        if (event.detail === 0) {
          keyboardContinuation.current = { button: event.currentTarget, index: items.length, project }
        }
      }} />
      <OtherProjectRequests count={otherProjectRequestCount} />
    </section>
  )
}

function OtherProjectRequests({ count }) {
  if (!(count > 0)) return null
  return (
    <div className="reports-other-requests">
      <p>You have {count === 1 ? '1 request in another project.' : `${count} requests in other projects.`}</p>
      <div className="reports-other-request-links">
        <BoardLink href={projectHref('#reports', 'all')}>All projects</BoardLink>
        <BoardLink href={projectHref('#inbox', 'all')}>Inbox</BoardLink>
      </div>
    </div>
  )
}

class TeamAsksPanel extends React.Component {
  section = React.createRef()

  getSnapshotBeforeUpdate(previousProps) {
    return !previousProps.hidden && this.props.hidden && this.section.current?.contains(document.activeElement)
  }

  componentDidUpdate(_previousProps, _previousState, hadFocus) {
    if (hadFocus && document.activeElement === document.body) {
      this.props.returnFocus.current?.focus({ preventScroll: true })
    }
  }

  render() {
    if (this.props.hidden) return null
    return <section ref={this.section} className="reports-needs-you" aria-labelledby="reports-team-asks-title">
      {this.props.children}
    </section>
  }
}

function TeamAsksSection({ project, revision, returnFocus }) {
  const page = useLoadedPages('/notifications/team-asks', { ...(project ? { project } : { scope: 'all' }),
    state: 'open', count: 'true' }, revision, { limit: 3, keepErrorWhilePending: true })
  const items = page.data?.items
  const { heading, retry } = useSectionRetry(page)
  const failure = page.error ?? page.retryError
  const empty = items?.length === 0 && !failure
  const populated = items?.length > 0

  return <TeamAsksPanel hidden={empty} returnFocus={returnFocus}>
    <div className="needs-you-heading">
      <h2 id="reports-team-asks-title" ref={heading} tabIndex={-1}>Team asks</h2>
      <BoardLink href={projectHref('#inbox?type=question&audience=team', project || 'all')}>View team asks</BoardLink>
      {populated && <RetainedReadStatus message="Couldn’t refresh Team asks." failed={Boolean(failure)}
        pending={page.pending} retry={retry}>
        {Number.isInteger(page.data?.actionable_count) && `${page.data.actionable_count} open`}
      </RetainedReadStatus>}
    </div>
    {populated && <ul role="list">
      {items.map(({ item, effective_priority: priority }) => <li key={item.id}>
        <BoardLink href={attentionTicketHref(item.task_id, item.task_key, item.id, project || 'all')}>
          <span className="team-ask-preview">
            <span className="needs-you-task">
              <span className="ticket-id">{item.task_key}</span> <MarkdownInline text={item.task_title} links={false} />
            </span>
            <span className="team-ask-prompt"><MarkdownInline text={item.reason} links={false} /></span>
          </span>
          <span className="needs-you-action">
            <RequestKind kind="ask" hasChoices={item.choices?.length > 0} />
            <PriorityCue priority={priority} />
            <RequestParticipant identity={item.sender} profile={item.sender_profile} />
            <span className="needs-you-age"><ReportTime at={item.raised_at} linked /></span>
          </span>
        </BoardLink>
      </li>)}
    </ul>}
    {!populated && <ResourceStatus resource={{ ...page, retry }} label="team asks" />}
  </TeamAsksPanel>
}

function ProjectReports({ revision, project, projectNames, hideRequests, viewer, view, heading, assigneeControl, teamAsks, sharedRequests, team }) {
  const watching = view === 'watching'
  const showNeedsYou = Boolean(viewer && !watching)
  const [accessAttempt, checkAccess] = useState(0)
  const [accessFailure, setAccessFailure] = useState(null)
  const localRequests = useNeedsYou(project, revision, showNeedsYou && !team, accessAttempt)
  const needsYou = sharedRequests || localRequests
  const filters = {
    view, ...(projectNames ? { scope: 'all' } : { project }), ...(hideRequests && { hide_requests: true }),
    ...(!watching && viewer?.kind === 'human' && { include_self: true }),
  }
  const page = useLoadedPages('/reports', { ...filters, summary: true }, revision, {
    keepErrorWhilePending: showNeedsYou, cacheScope: accessAttempt,
  })
  const reportQuery = queryPath('/reports', filters)
  const summaryDenied = [401, 403, 404].includes(page.error?.status)
  const needsYouDenied = [401, 404].includes(needsYou.error?.status)
  const accessError = summaryDenied ? page.error : needsYouDenied && needsYou.error
  const checkingAccess = page.pending || (showNeedsYou && needsYou.pending)
  const accessConfirmed = !checkingAccess && page.data && !page.error
    && (!showNeedsYou || (needsYou.data && !needsYou.error))

  // Keep the denial visible across filter changes until both scoped reads succeed.
  useLayoutEffect(() => {
    if (accessFailure && accessFailure.query !== reportQuery) {
      setAccessFailure({ ...accessFailure, query: reportQuery })
      checkAccess(attempt => attempt + 1)
    } else if (accessError && (showNeedsYou || accessFailure)) {
      if (accessError !== accessFailure?.error) setAccessFailure({ query: reportQuery, error: accessError })
    } else if (accessFailure && accessConfirmed) {
      setAccessFailure(null)
    }
  }, [accessConfirmed, accessError, accessFailure, reportQuery, showNeedsYou])

  const showOtherProjectRequests = !needsYou.pending || Boolean(needsYou.data || needsYou.error)
  const otherProjectRequestCount = viewer && project && showOtherProjectRequests ? page.data?.other_project_request_count : 0
  const { data: projectLinks } = useResource(project ? `/projects/${encodeURIComponent(project)}/links` : null, revision)
  const [bodyShown, setBodyShown] = useState(false)
  const [watchStatus, setWatchStatus] = useState('')
  const retryFocus = useRef(null)
  const initialLoading = !bodyShown && page.pending
  useLayoutEffect(() => {
    if (!initialLoading && !bodyShown) setBodyShown(true)
  }, [initialLoading, bodyShown])
  useLayoutEffect(() => {
    if (accessFailure || page.pending || page.error || !retryFocus.current) return
    if (!retryFocus.current.isConnected && document.activeElement === document.body) heading.current?.focus({ preventScroll: true })
    retryFocus.current = null
  }, [accessFailure, heading, page.error, page.pending])
  const label = watching ? 'Watching' : view === 'all' ? 'Assignees' : 'Active assignees'
  const empty = watching ? 'Watch a person, DRI, ticket, or goal to see updates here.' : view === 'all' ? 'No assignees.'
    : 'No active assignees.'

  function onWatchChanged(control, name, mode = 'off') {
    setWatchStatus(mode === 'off' ? `Stopped watching ${name}.` : '')
    page.retry()
    if (mode !== 'off') return
    return () => {
      if (document.activeElement !== control) return
      const controls = [...(control.closest('.report-list')
        ?.querySelectorAll('.report-unwatch > button, .watch-delivery-buttons button') ?? [])]
      const index = controls.indexOf(control)
      const row = control.closest('.task-row')
      const removedGroup = control.closest('.watch-delivery-buttons')
      const available = item => !removedGroup?.contains(item) && !item.disabled && item.getAttribute('aria-disabled') !== 'true'
      const next = controls.find(item => row?.contains(item) && available(item))
        ?? [...controls.slice(index + 1), ...controls.slice(0, index).reverse()].find(available)
      const target = next ?? heading.current
      target?.focus()
    }
  }

  function retryReports() {
    if (document.activeElement?.matches('button, select')) retryFocus.current = document.activeElement
    page.retry()
  }

  function retryAccess() {
    retryFocus.current = document.activeElement
    sharedRequests?.retry()
    checkAccess(attempt => attempt + 1)
  }
  const blocked = accessFailure || (showNeedsYou && accessError)
  if (blocked) {
    return <ResourceStatus resource={{
      error: accessError || accessFailure?.error, pending: checkingAccess, retry: retryAccess,
    }} label="reports" />
  }
  if (initialLoading && !showNeedsYou) return <ResourceStatus resource={{ pending: true }} label="reports" />
  return (
    <>
      {!team && <div className={teamAsks && !watching ? 'report-request-panels' : undefined}>
        {(showNeedsYou || otherProjectRequestCount > 0) &&
          <NeedsYouSection page={showNeedsYou ? needsYou : {}} project={project} showQuestionsLink={showNeedsYou}
            otherProjectRequestCount={otherProjectRequestCount} returnFocus={heading} teamAsks={teamAsks} />}
        {teamAsks && !watching && <TeamAsksSection project={project} revision={revision} returnFocus={assigneeControl} />}
      </div>}
      {team && <OtherProjectRequests count={otherProjectRequestCount} />}
      <ReportsLayout sidebar={watching ? null :
        <QueuedAsks revision={revision} project={project} projectNames={projectNames} viewer={viewer} />}>
        {watching && viewer && <p className="visually-hidden" role="status">{watchStatus}</p>}
        <ResourceStatus resource={viewer ? { ...page, retry: retryReports } : page} label="reports" />
        {page.data?.items.length === 0 && <p className="section-message" role="status">{empty}</p>}
        <AssigneeReportList compact={team && !watching} entries={page.data?.items} label={label} revision={revision} project={project}
          projectNames={projectNames} reportFilters={filters} onWatchChanged={watching && viewer ? onWatchChanged : undefined} />
        <LoadMore page={page} label="assignees" />
      </ReportsLayout>
      {project && <ProjectLinks links={projectLinks?.links} />}
    </>
  )
}

const assigneeViews = [
  { value: 'active', label: 'Active' },
  { value: 'all', label: 'All' },
]

const signedAssigneeViews = [...assigneeViews, { value: 'watching', label: 'Watching' }]

export default function Reports({
  revision, viewer, project, projects, assigneeView = 'active',
  onAssigneeViewChange, presenceScope, hideRequests, onClearHiddenRequests, teamAsks, team, sharedRequests,
}) {
  const view = assigneeView === 'watching' && !viewer ? 'active' : assigneeView
  const presence = viewer?.kind === 'human' && presenceScope &&
    <ReportPresence key={`${viewer.id}:${presenceScope}`} scope={presenceScope} />
  const reportProps = { revision, viewer, view, hideRequests, teamAsks, team, sharedRequests }
  const heading = useRef(null)
  const assigneeControl = useRef(null)
  const projectNames = useMemo(() => projects && new Map(projects.map(({ prefix, title }) => [prefix, title])), [projects])
  return (
    <section className="reports reports-summary" aria-labelledby="reports">
      <ReportsHeading titleText={team ? 'Who’s working on what' : undefined} headingId="reports" headingRef={heading} focusable={team || Boolean(viewer)}
        headingAside={!team && presence}>
        <SegmentedControl className="report-assignee-views" label="Assignees" value={view}
          options={viewer ? signedAssigneeViews : assigneeViews} onChange={onAssigneeViewChange} selectedRef={assigneeControl} />
        {hideRequests && <HiddenPeerRequests onClear={onClearHiddenRequests} />}
      </ReportsHeading>
      <ProjectReports key={`${viewer?.id ?? ''}:${projects ? 'all' : project}`} {...reportProps}
        project={projects ? undefined : project} projectNames={projectNames} heading={heading} assigneeControl={assigneeControl} />
      {team && presence && <div className="report-live"><strong>Live presence</strong>{presence}</div>}
    </section>
  )
}
