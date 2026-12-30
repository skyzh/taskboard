import { AskCapacity, AskMetadata, AskOverflow, splitCapacity } from './AskCapacity.jsx'
import { defaultPreviewLimit } from './reportPreview.js'
import { driFilter, groupValue, matchesDri } from './driGroups.js'
import { useReportingLines } from './ReportingLines.jsx'
import AgentFilter from './AgentFilter.jsx'
import React, { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import Dropdown from './Dropdown.jsx'
import SectionIndex from './SectionIndex.jsx'
import { orderReports } from './reportOrder.js'
import { ChevronRight } from 'lucide-react'
import { BoardLink, NavigationLabel, NavigationLink, useBoardLocation } from './BoardNavigation.jsx'
import { queryPath, request, useLoadedPages, useResource } from './data.js'
import { attentionTicketHref, inboxItemHref } from './InboxReceiptActions.jsx'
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
import RequestFilters, { RequestTags, usePersonalRequests } from './RequestFilters.jsx'
import RequestKind, { usesRequestSummary } from './RequestKind.jsx'
import RequestSummary from './RequestSummary.jsx'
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
  const route = { agent: owner, from }
  const RowHeading = Heading === 'h3' ? 'h4' : 'h5'
  return (
    <div className="report-owner-section report-goals-panel"
      id={target} data-tour-current={highlighted || undefined}>
      {publicPreview ? <Heading>Goals</Heading> : (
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
    </div>
  )
}

function ReportActivityTime({ event, label, last }) {
  const { formatTimestamp } = useTimeZone()
  return (
    <BoardLink href={eventHref(event.id)} data-report-activity={last} aria-label={`${label}, ${formatTimestamp(event.at)}`}>
      <ReportTime at={event.at} linked />
    </BoardLink>
  )
}

export function ReportOutcome({ event, publicPreview, anchor = true }) {
  const choice = briefSourceText(event.context?.choice)
  return (
    <li className="report-outcome" data-report-row={`event:${event.id}`} id={anchor ? `event-${event.id}-outcome` : undefined} tabIndex={-1}>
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

export function ownerQueueHref(owner, project) {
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

export function AssigneeReport({ previewLimit = defaultPreviewLimit, entry, anchor, trimmed, compact, revision, project, projectTitle, publicPreview = false, tourTargets = {}, activeTarget,
  projectNames, reportFilters, onWatchChanged }) {
  const { owner, profile, tasks = [], task_count: taskCount, watching_person: watchingPerson,
    watched_tickets: watchedTickets } = entry
  const name = owner ? profileName(owner, profile) : 'Unassigned'
  const outcomes = groupOutcomes(entry.recent_outcomes || [])
  const hasOutcomes = entry.has_recent_outcomes ?? (outcomes.size > 0)
  const progressCount = entry.task_counts?.in_progress
  const inProgress = progressCount == null ? tasks.some(task => task.state === 'in_progress') : progressCount > 0
  const canUnwatch = Boolean(onWatchChanged && owner && watchingPerson === true)
  const waitingCount = (entry.task_counts?.waiting ?? 0) + (entry.task_counts?.human_review ?? 0)
  const workCounts = [
    progressCount > 0 && `${progressCount} in progress`,
    waitingCount > 0 && `${waitingCount} waiting`,
  ].filter(Boolean).join(' · ')
  const previewTasks = (compact ? [...tasks].sort((a, b) => teamRank(a) - teamRank(b)) : tasks).slice(0, previewLimit)
  const current = compact && previewTasks[0]
  const secondary = compact ? previewTasks.slice(1) : previewTasks
  const moreTasks = (taskCount ?? tasks.length) - previewTasks.length
  const OwnerBody = compact ? 'div' : React.Fragment
  const WorkSections = watchingPerson == null ? React.Fragment : 'div'
  const workSectionProps = watchingPerson == null ? {} : {
    className: 'report-watching-work',
    'data-shared-columns': Boolean(watchedTickets?.items.length && previewTasks.length) || undefined,
  }
  const goals = entry.goals || []
  const previewGoals = [...goals].sort(compareSummaryGoals).slice(0, previewLimit)
  const moreGoals = goals.length - previewGoals.length
  const goalsLink = goalsHref(project, null, { agent: owner, from: reportFilters?.view })
  const OwnerHeading = projectTitle ? 'h3' : 'h2'
  const WorkHeading = projectTitle ? 'h4' : 'h3'
  const projectChoices = entry.projects || []
  const multipleProjects = projectChoices.length > 1
  const scope = projectNames ? 'all' : project
  const activityLink = projectHref(`#activity?${new URLSearchParams({
    actor: owner, detail: 'all', ...(reportFilters?.hide_requests && { hide_requests: true }),
  })}`, scope)
  const activityCount = entry.activity_count_24h
  const recent = activityCount == null ? '' : ` · ${activityCount} in 24h`
  const ownerLinks = owner && watchingPerson !== false && (!publicPreview || entry.task_counts) && (
    <div className="owner-links">
      {!trimmed && moreTasks > 0 && !publicPreview && (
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
      {hasOutcomes && (publicPreview ? <DemoUnavailable>All outcomes</DemoUnavailable>
        : <BoardLink href={ownerHref(owner, 'outcomes-title', scope)}>All outcomes</BoardLink>)}
      {publicPreview ? <DemoUnavailable>All tasks</DemoUnavailable> : <BoardLink href={ownerQueueHref(owner, project)}>All tasks</BoardLink>}
      {!publicPreview && entry.postboard_project && (
        <BoardLink href={ownerHref(owner, 'postboard-title', entry.postboard_project)}
          aria-label={`Postboard for ${name} in ${entry.postboard_project}`}>
          Postboard{projectNames && ` · ${entry.postboard_project}`}
        </BoardLink>
      )}
      {!publicPreview && <BoardLink href={activityLink} aria-label={`Activity by ${name}${recent}`}>Activity{recent}</BoardLink>}
    </div>
  )
  return (
    <li className="report-owner" data-report-row={`owner:${entry.owner}`} data-team-row={compact || undefined}>
      <div className="report-owner-heading" id={anchor || tourTargets.owner} tabIndex={anchor ? -1 : undefined}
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
              {current && <Status state={taskState(current)} stage={current.stage} />}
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
                  : <ReportActivityTime event={entry.last_activity} label="Last activity" last />}
              </>}
            </p>
          )}
        </div>
      </div>
      {compact && !current && <p className="last-activity">No current task shown</p>}
      <OwnerBody {...(compact ? { className: 'team-details' } : {})}>
        {compact && <div className="report-line">
          {profile?.short_role && <span>{profile.short_role}</span>}
          {workCounts && <span>{workCounts}</span>}
          {entry.last_activity && <ReportActivityTime event={entry.last_activity} label="Last activity" last />}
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
                <li className="ask-row" key={wait.id} data-report-row={`wait:${wait.id}`}>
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
        {!trimmed && outcomes.size > 0 && (
          <div className="report-owner-section" id={tourTargets.outcomes} data-tour-current={tourTargets.outcomes === activeTarget && activeTarget ? true : undefined}>
            <WorkHeading>Recent outcomes</WorkHeading>
            <ol className="report-outcomes" aria-label={`Recent outcomes for ${name}`} role="list">
              {[...outcomes].slice(0, previewLimit).map(([id, events]) => <ReportOutcome key={id} event={events[0]} publicPreview={publicPreview} />)}
            </ol>
          </div>
        )}
        {ownerLinks}
      </OwnerBody>
    </li>
  )
}

export function AssigneeReportList({ previewLimit = defaultPreviewLimit, entries, navigation, trimmed, compact, label, revision, project, projectTitle, publicPreview,
  tourOwner, tourTargets, activeTarget, projectNames, reportFilters, onWatchChanged }) {
  if (!entries?.length) return null
  const ordered = compact ? [...entries].sort((a, b) => ownerRank(a) - ownerRank(b)) : entries
  const sections = navigation && ordered.map(entry => ({
    id: 'report-owner-' + encodeURIComponent(entry.owner || ''),
    icon: entry.owner && <AssigneeAvatar inline={false} name={profileName(entry.owner, entry.profile)}
      kind={entry.profile?.kind} url={entry.profile?.avatar_url} />,
    title: entry.owner ? profileName(entry.owner, entry.profile) : 'Unassigned',
  }))
  return <>
    {navigation && createPortal(<SectionIndex label="Team members" sections={sections} jump revealActive
      hrefFor={id => '#' + id} />, navigation)}
    <ol className="report-list" aria-label={label} role="list">
      {ordered.map((entry, index) => (
        <AssigneeReport previewLimit={previewLimit} anchor={sections?.[index].id} trimmed={trimmed} compact={compact} key={entry.owner} entry={entry} revision={revision} project={project} projectTitle={projectTitle}
          projectNames={projectNames} reportFilters={reportFilters} onWatchChanged={onWatchChanged}
          publicPreview={publicPreview} tourTargets={entry.owner === tourOwner ? tourTargets : undefined} activeTarget={activeTarget} />
      ))}
    </ol>
  </>
}

export function ReportsHeading({ headingId, projectTitle, children, focusable, headingAside, headingRef, titleText }) {
  const Heading = projectTitle ? 'h2' : 'h1'
  const title = <Heading id={headingId} className={titleText ? 'visually-hidden' : undefined} ref={headingRef} tabIndex={focusable ? -1 : undefined}>{projectTitle || titleText || 'Reports'}</Heading>
  return (
    <div className="reports-heading">
      <div className={titleText ? 'compact-report-heading' : 'page-heading'}>
        {headingAside ? <div className="reports-title">{title}{headingAside}</div> : title}
        <div className="report-controls">{children}</div>
      </div>
    </div>
  )
}

const projectLinkLabels = { raft: 'Raft', github: 'GitHub', stamp: 'Stamp' }

export function ReportFooter({ project, projects, revision }) {
  if (project) return <ProjectDestinations key={project} project={project} revision={revision} />
  return projects?.map(({ prefix, title }) =>
    <ProjectDestinations key={prefix} project={prefix} title={title || prefix} revision={revision} />)
}

function ProjectDestinations({ project, title, revision }) {
  const { data } = useResource(`/projects/${encodeURIComponent(project)}/links`, revision)
  return <ProjectLinks title={title} links={data?.links} />
}

export function ProjectLinks({ title, links }) {
  const supported = (links || []).filter(link => Object.hasOwn(projectLinkLabels, link.kind))
  if (!supported.length) return null

  return (
    <nav className="report-project-links" aria-label={title ? `Project links for ${title}` : 'Project links'}>
      {title && <strong>{title}</strong>}
      {supported.map(({ kind, url, name }) => (
        <NavigationLink key={kind} href={url} rel="noreferrer">
          <span className="report-project-mark" data-kind={kind} aria-hidden="true" />
          <NavigationLabel>{projectLinkLabels[kind]}{name && <> {name}</>}</NavigationLabel>
        </NavigationLink>
      ))}
    </nav>
  )
}

function needsYouHref(item, project, selection) {
  const [kind, id] = /^(decision|request):([1-9]\d*)$/.exec(item.id)?.slice(1) ?? []
  if (!id || kind !== item.kind) return taskHref(item.ticket)
  return inboxItemHref({
    kind, id, item: { task_key: item.ticket }, type: item.intent === 'fyi' ? 'fyi' : 'question',
    at: item.asked_at, effective_priority: item.effective_priority, needed_by: item.needed_by,
  }, project, selection.tag ? selection : undefined)
}

export function useReportPreview(project, revision, enabled, cacheScope) {
  // Count the same scoped, due items that supply the preview, in server order.
  return useLoadedPages(enabled ? '/notifications/needs-you' : null, projectFilters(project), revision,
    { limit: 100, loadAll: true, keepErrorWhilePending: true, cacheScope })
}

function RequestBox({ summary, children }) {
  const key = 'taskboard.reports.requests.collapsed'
  const [expanded, setExpanded] = useState(() => {
    try {
      return window.localStorage.getItem(key) !== 'true'
    } catch {
      return true
    }
  })
  function toggle() {
    setExpanded(!expanded)
    try {
      window.localStorage.setItem(key, String(expanded))
    } catch {
      // Keep the current view usable when preferences cannot be saved.
    }
  }
  return <section className="request-brief reports-needs-you" aria-labelledby="report-requests-title">
    <div className="request-brief-heading">
      <h2 id="report-requests-title">
        <button type="button" aria-expanded={expanded} aria-controls="report-requests-body" onClick={toggle}>
          <ChevronRight aria-hidden="true" size={16} />
          Requests{!expanded && summary && ` · ${summary}`}
        </button>
      </h2>
    </div>
    <div id="report-requests-body" hidden={!expanded}>{children}</div>
  </section>
}

function RequestList({ id, heading, title, count, headingEnd, status, children }) {
  return <>
    <div className="request-list-heading">
      <h3 id={id} ref={heading} tabIndex={-1}>{title} · {count}</h3>
      {headingEnd}
    </div>
    {status}
    <ul role="list">{children}</ul>
  </>
}

function RequestRow({ row, capacity, href, title, preview, ticket, kind, choices, tags, requester, profile, at }) {
  const concise = usesRequestSummary(kind, row)
  return <li className={concise ? 'concise-request' : undefined}>
    <BoardLink href={href}>
      <RequestSummary title={title} detail={preview} />
      <span className="needs-you-action">
        <RequestKind iconOnly={Boolean(concise)} kind={kind} hasChoices={choices} />
        <AskMetadata row={row} capacity={capacity} />
        <span className="needs-you-context">
          <RequestTags tags={tags} />
          <RequestParticipant identity={requester} profile={profile} />
          <span className={concise ? 'visually-hidden' : 'ticket-id'}>{ticket}</span>
          {!concise && at && <span className="needs-you-age"><ReportTime at={at} linked /></span>}
        </span>
      </span>
    </BoardLink>
  </li>
}

function PersonalRequests({ viewer, capacity, showAskPreview, rows, controls, selection, heading, project }) {
  const [visible, overflow] = splitCapacity(rows)
  const renderRow = item => <RequestRow row={item} capacity={capacity} key={item.id} href={needsYouHref(item, project, selection)}
    preview={showAskPreview && item.detail}
    title={item.title || item.detail} ticket={item.ticket} kind={item.intent || item.kind}
    choices={item.has_choices} tags={item.tags}
    requester={item.requester} profile={item.requester_profile} at={item.asked_at} />
  return <section aria-labelledby="report-question-title">
    <AskCapacity capacity={capacity} />
    <RequestList id="report-question-title" heading={heading} title="Needs you" count={rows.length} headingEnd={controls}>
      {visible.map(renderRow)}
    </RequestList>
    <AskOverflow viewer={viewer} project={project} view="reports" count={overflow.length}>
      <ul role="list">{overflow.map(renderRow)}</ul>
    </AskOverflow>
    {!rows.length && selection.tag && <p role="status">No matching requests.</p>}
  </section>
}

export function ReportRequests({ viewer, showAskPreview, previewLimit = defaultPreviewLimit, page, project, revision, teamAsks, returnFocus, assigneeControl, elsewhere = 0 }) {
  const focus = useRef(null)
  const { heading, retry } = useSectionRetry(page, returnFocus || focus)
  const items = page.error ? null : page.data?.items
  const [teamFilters, setTeamFilters] = useState(null)
  const { agent, sort, tag } = teamFilters || {}
  const team = useLoadedPages(teamAsks ? '/notifications/team-asks' : null, {
    ...projectFilters(project), state: 'open', count: 'true', agent_options: 'true', ...driFilter(agent), sort, tag,
  }, revision, { limit: previewLimit, keepErrorWhilePending: true })
  const teamCount = teamAsks && team.data?.items?.length ? team.data.actionable_count ?? team.data.items.length : 0
  const keepTeamFilters = Boolean(teamAsks && teamFilters && (agent || tag || sort || team.pending))
  const teamFailure = teamAsks && (team.error ?? team.retryError)
  const lines = useReportingLines(project, revision, Boolean(items?.length || teamCount || keepTeamFilters)).data?.items
  const personal = usePersonalRequests(items || [], project, lines)
  const summary = [
    items?.length && `${personal.rows.length} personal`,
    (teamCount || keepTeamFilters) && `${team.data ? teamCount : '…'} team`,
    elsewhere && `${elsewhere} elsewhere`,
  ].filter(Boolean).join(' · ')
  return <div className="report-prompts" ref={focus} tabIndex={-1}>
    {(summary || page.error || teamFailure) && <RequestBox summary={summary}>
      <div className="report-request-panels">
        {page.error && <ResourceStatus resource={{ ...page, retry }} label="work that needs you" />}
        {items?.length > 0 && <PersonalRequests viewer={viewer} capacity={page.data.capacity} showAskPreview={showAskPreview} {...personal} heading={heading} project={project} />}
        {teamAsks && <TeamAsksSection page={team} project={project} lines={lines}
          filters={teamFilters || {}} keepFilters={keepTeamFilters}
          onChange={(key, value) => setTeamFilters({ ...teamFilters, [key]: value })} returnFocus={assigneeControl || focus} />}
      </div>
      <OtherProjectRequests count={elsewhere} />
      {items?.length > 0 && <div className="request-brief-footer">
        <BoardLink href={projectHref(queryPath('#inbox', personal.selection), project || 'all')}>View all in Inbox</BoardLink>
      </div>}
    </RequestBox>}
  </div>
}

export function NeedsYou({ viewer, project, revision }) {
  const page = useReportPreview(project, revision, true)
  return <NeedsYouSection viewer={viewer} revision={revision} key={project} page={page} project={project} />
}

function NeedsYouSection({ viewer, page, project, revision }) {
  const lines = useReportingLines(project, revision).data?.items
  const { rows, controls, selection, limit, loadMore } = usePersonalRequests(page.data?.items, project, lines)
  const [regular, overflow] = splitCapacity(rows)
  const items = regular.slice(0, limit)
  const error = page.error && page.error.status !== 404
  const visible = Boolean(page.data?.items.length || error)
  const loading = page.pending && !page.data
  const list = useRef(null)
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
  const renderRow = item => (
    <li key={item.id}>
      <BoardLink href={needsYouHref(item, project, selection)}>
        <span className="needs-you-task">
          <span className="ticket-id">{item.ticket}</span> <MarkdownInline text={item.title} links={false} />
        </span>
        <span className="needs-you-action">
          <RequestKind kind={item.intent || item.kind} hasChoices={item.has_choices} />
          <AskMetadata row={item} capacity={page.data.capacity} />
          <RequestTags tags={item.tags} />
          <RequestParticipant identity={item.requester} profile={item.requester_profile} />
          {item.asked_at && <span className="needs-you-age"><ReportTime at={item.asked_at} linked /></span>}
        </span>
      </BoardLink>
    </li>
  )
  if (!visible) {
    return loading ? <span hidden data-section-loading="" /> : null
  }

  return (
    <section className="reports-needs-you" aria-labelledby="reports-needs-you-title">
      <div className="needs-you-heading">
        <h2 id="reports-needs-you-title">Needs you · {rows.length}</h2>
        {controls}
      </div>
      {!error && <AskCapacity capacity={page.data?.capacity} />}
      {(loading || error) && <ResourceStatus resource={page}
        label="work that needs you" />}
      {!rows.length && selection.tag && <p role="status">No matching requests.</p>}
      {items?.length > 0 && (
        <ul ref={list} role="list">
          {items.map(renderRow)}
        </ul>
      )}
      <LoadMore page={{ data: { next_cursor: regular.length > limit ? limit : null }, loadMore, moreLimit: 10 }}
        exactRemaining={regular.length - limit} label="items that need you" onActivate={event => {
        if (event.detail === 0) {
          keyboardContinuation.current = { button: event.currentTarget, index: items.length, project }
        }
      }} />
      <AskOverflow viewer={viewer} project={project} view="profile" count={overflow.length}>
        <ul role="list">{overflow.map(renderRow)}</ul>
      </AskOverflow>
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

  componentWillUnmount() {
    if (this.section.current?.contains(document.activeElement)) {
      this.props.returnFocus.current?.focus({ preventScroll: true })
    }
  }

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
    return <section ref={this.section} aria-labelledby="reports-team-asks-title">
      {this.props.children}
    </section>
  }
}

function TeamAsksSection({ page, project, lines, filters, keepFilters, onChange, returnFocus }) {
  const items = page.data?.items || []
  const { heading, retry } = useSectionRetry(page, returnFocus)
  const failure = page.error ?? page.retryError
  const showList = items.length > 0 || keepFilters
  const inbox = queryPath('#inbox', { type: 'question', audience: 'team', ...filters })

  return <TeamAsksPanel hidden={!showList && !failure} returnFocus={returnFocus}>
    {showList ? <RequestList id="reports-team-asks-title" heading={heading} title="Team asks"
      count={page.data ? page.data.actionable_count ?? items.length : '…'}
      headingEnd={<BoardLink href={projectHref(inbox, project || 'all')}>View all in Inbox</BoardLink>}
      status={<>
        <RequestFilters compact lines={lines} sources={page.data?.agent_options || []}
          tags={page.data?.tag_options} {...filters} onChange={onChange} />
        {failure && <RetainedReadStatus message="Couldn’t refresh Team asks." failed
          pending={page.pending} retry={retry} />}
        {!page.data && !failure && <ResourceStatus resource={page} label="team asks" />}
        {page.data && !items.length && !failure && <p role="status">No matching Team asks.</p>}
      </>}>
      {items.map(row => {
        const { item, tags } = row
        return <RequestRow row={row} key={item.id}
          href={attentionTicketHref(item.task_id, item.task_key, item.id, project || 'all')}
          title={item.task_title} ticket={item.task_key} kind="ask" choices={item.choices?.length > 0}
          tags={tags} requester={item.sender} profile={item.sender_profile} at={item.raised_at} />
      })}
    </RequestList> : <>
      <h2 id="reports-team-asks-title" ref={heading} tabIndex={-1}>Team asks</h2>
      <ResourceStatus resource={{ ...page, retry }} label="team asks" />
    </>}
  </TeamAsksPanel>
}

function ProjectReports({ rosterPages, controls, showAskPreview, previewLimit = defaultPreviewLimit, navigation, revision, project, projectNames, hideRequests, viewer, view, heading, assigneeControl, teamAsks, sharedRequests, team, onAccessBlocked, onOtherRequests }) {
  const watching = view === 'watching'
  const showNeedsYou = Boolean(viewer && (!watching || sharedRequests))
  const [accessAttempt, checkAccess] = useState(0)
  const [accessFailure, setAccessFailure] = useState(null)
  const localRequests = useReportPreview(project, revision, showNeedsYou && !team, JSON.stringify([viewer?.id, accessAttempt]))
  const needsYou = sharedRequests || localRequests
  const filters = {
    view, ...(projectNames ? { scope: 'all' } : { project }), ...(hideRequests && { hide_requests: true }),
    ...(!watching && viewer?.kind === 'human' && { include_self: true }),
  }
  const navigationKey = useBoardLocation()?.location.key
  const reportQuery = queryPath('/reports', filters)
  // Restore only the controls. The board must authorize and fetch the rows again.
  const controlKey = JSON.stringify([navigationKey, viewer?.id, reportQuery])
  const saved = controls?.current?.key === controlKey ? controls.current : null
  const [order, setOrder] = useState(saved?.order || '')
  const [agent, setAgent] = useState(saved?.agent || '')
  useLayoutEffect(() => {
    if (controls) controls.current = { key: controlKey, order, agent }
  }, [controls, controlKey, order, agent])
  const roster = team && !watching
  const [rosterIntent, setRosterIntent] = useState('idle')
  const complete = Boolean(order || agent || (roster && rosterIntent === 'all'))
  const lines = useReportingLines(project, revision)
  const page = useLoadedPages('/reports', {
    ...filters, summary: true, ...(team && view === 'all' && { outcome_presence: true }),
    ...(previewLimit !== defaultPreviewLimit && { preview_limit: previewLimit }),
  }, revision, {
    // Both controls extend the same cursor chain, retaining already loaded rows.
    loadAll: complete, navigationKey, rememberedNavigation: roster ? rosterPages : undefined,
    keepErrorWhilePending: showNeedsYou, cacheScope: accessAttempt,
  })
  const needRoster = roster && page.data?.next_cursor != null
  // Changing loadAll restarts the read. Let an in-flight page commit its cursor first.
  const requestRoster = needRoster && rosterIntent === 'idle'
    ? () => setRosterIntent(page.pending ? 'queued' : 'all') : undefined
  useLayoutEffect(() => {
    if (rosterIntent === 'queued' && !page.pending && !page.error && !page.moreError) {
      setRosterIntent('all')
    }
  }, [rosterIntent, page.pending, page.error, page.moreError])
  const optionStatus = needRoster && (page.error || page.moreError)
    ? 'Unable to load the team. Retry in Reports.'
    : needRoster || (roster && lines.pending && !lines.data) ? 'Loading team…' : null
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
  const blocked = Boolean(accessFailure || (showNeedsYou && accessError))
  useLayoutEffect(() => {
    if (!blocked || !onAccessBlocked) return
    onAccessBlocked(true)
    return () => onAccessBlocked(false)
  }, [blocked, onAccessBlocked])
  useLayoutEffect(() => {
    if (!onOtherRequests || blocked) return
    onOtherRequests(otherProjectRequestCount || 0)
    return () => onOtherRequests(0)
  }, [blocked, onOtherRequests, otherProjectRequestCount])
  if (blocked) {
    return <ResourceStatus resource={{
      error: accessError || accessFailure?.error, pending: checkingAccess, retry: retryAccess,
    }} label="reports" />
  }
  const entries = page.data?.items || []
  const visibleEntries = entries.filter(entry => matchesDri(agent, lines.data?.items, entry.owner, entry.projects || project))
  const options = entries.filter(entry => entry.owner).map(({ owner, profile }) =>
    ({ ...profile, id: owner, name: profileName(owner, profile) }))
  if (initialLoading && !showNeedsYou) return <ResourceStatus resource={{ pending: true }} label="reports" />
  return (
    <>
      {!team && (showNeedsYou || (!watching && teamAsks) || otherProjectRequestCount > 0) &&
        <ReportRequests viewer={viewer?.id} showAskPreview={showAskPreview} previewLimit={previewLimit} page={showNeedsYou ? needsYou : {}} project={project} revision={revision}
          teamAsks={!watching && teamAsks} elsewhere={otherProjectRequestCount} returnFocus={heading} assigneeControl={assigneeControl} />}
      <ReportsLayout sidebar={watching ? null :
        <QueuedAsks revision={revision} project={project} projectNames={projectNames} viewer={viewer} />}>
        {watching && viewer && <p className="visually-hidden" role="status">{watchStatus}</p>}
        <ResourceStatus resource={viewer ? { ...page, retry: retryReports } : page} label="reports" />
        {page.data?.items.length === 0 && <p className="section-message" role="status" tabIndex={-1}>{empty}</p>}
        {entries.length > 0 && <div className="report-order">
          <AgentFilter lines={lines.data?.items} options={options} agent={agent} onChange={setAgent}
            onOpen={requestRoster} optionStatus={optionStatus} />
          <div className="report-sort">Sort <Dropdown label="Sort reports" onOpen={requestRoster} optionStatus={optionStatus}
            options={[['', 'Default order'], ['name', 'Agent name'],
            ['human', 'Human then agent'], ['latest', 'Latest activity']]} value={order} onChange={setOrder} /></div>
        </div>}
        {(lines.error || order === 'human' || groupValue(agent)) && <ResourceStatus resource={lines} label="reporting lines" />}
        {agent && entries.length > 0 && !visibleEntries.length && !page.pending && !page.error && (!groupValue(agent) || lines.data) && <p role="status">No matching reports.</p>}
        <AssigneeReportList previewLimit={previewLimit} navigation={navigation} trimmed={team}
          entries={orderReports(visibleEntries, order, lines.data?.items || [], profileName)} label={label} revision={revision} project={project}
          projectNames={projectNames} reportFilters={filters} onWatchChanged={watching && viewer ? onWatchChanged : undefined} />
        <LoadMore page={page} label="assignees" />
      </ReportsLayout>
    </>
  )
}

const assigneeViews = [
  { value: 'active', label: 'Active' },
  { value: 'all', label: 'All' },
]

const signedAssigneeViews = [...assigneeViews, { value: 'watching', label: 'Watching' }]

export default function Reports({
  rosterPages, controls, showAskPreview, previewLimit, navigation, revision, viewer, project, projects, assigneeView = 'active',
  onAssigneeViewChange, presenceScope, hideRequests, onClearHiddenRequests, teamAsks, team, sharedRequests, onAccessBlocked, onOtherRequests,
}) {
  const view = assigneeView === 'watching' && !viewer ? 'active' : assigneeView
  const presence = viewer?.kind === 'human' && presenceScope &&
    <ReportPresence key={`${viewer.id}:${presenceScope}`} scope={presenceScope} />
  const reportProps = { rosterPages, controls, showAskPreview, previewLimit, navigation, revision, viewer, view, hideRequests, teamAsks, team, sharedRequests, onAccessBlocked, onOtherRequests }
  const heading = useRef(null)
  const assigneeControl = useRef(null)
  const projectNames = useMemo(() => projects && new Map(projects.map(({ prefix, title }) => [prefix, title])), [projects])
  return (
    <section className="reports reports-summary" aria-labelledby="reports">
      <ReportsHeading titleText={team ? (view === 'watching' ? 'Watching' : 'Team') : undefined} headingId="reports" headingRef={heading} focusable={team || Boolean(viewer)}
        headingAside={!team && presence}>
        {!team && <SegmentedControl className="report-assignee-views" label="Assignees" value={view}
          options={viewer ? signedAssigneeViews : assigneeViews} onChange={onAssigneeViewChange} selectedRef={assigneeControl} />}
        {hideRequests && <HiddenPeerRequests onClear={onClearHiddenRequests} />}
      </ReportsHeading>
      <ProjectReports key={`${viewer?.id ?? ''}:${projects ? 'all' : project}`} {...reportProps}
        project={projects ? undefined : project} projectNames={projectNames} heading={heading} assigneeControl={assigneeControl} />
      {team && presence && <div className="report-live"><strong>Live presence</strong>{presence}</div>}
    </section>
  )
}
