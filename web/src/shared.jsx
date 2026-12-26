import React, { useContext, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { BoardLink, NavigationLabel, NavigationLink, useBoardLocation } from './BoardNavigation.jsx'
import { legacyLocation, routeAddress } from './boardRoutes.js'
import {
  ArrowUpRight, Ban, Bookmark, Check, Circle, CircleQuestionMark, ClipboardList, Clock, CornerUpRight, Diamond,
  FileCheck, FileText, Flag, GitMerge, GitPullRequest, GitPullRequestClosed, Link2, ListChecks, LoaderCircle, MessageSquareText,
  MessagesSquare, Pause, PencilLine, Play, Plus, Rocket, RotateCcw, Tags, TriangleAlert, Undo2, Users, X,
} from 'lucide-react'
import { activityExtraText, hasExpandedDecisionText, waitLabel, waitTriggerLabel } from './workCopy.js'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { evidenceLinkLabel, markdownHref } from './sourceLinks.js'
import { browserTimeZoneFormatters, useTimeZone } from './timeZone.js'
import { ReportTime } from './ReportTime.jsx'
import { DemoUnavailable } from './DemoControl.jsx'
import { BoardOutageContext, ReadPlaceholder } from './BoardOutage.jsx'
import { isBackendError } from './boardAvailability.js'
import InlineMedia from './InlineMedia.jsx'
import { CompactSiteCredit, defaultSiteBranding } from './SiteBranding.jsx'

export const states = {
  human_review: 'Assigned to human',
  waiting: 'Waiting',
  in_progress: 'In progress',
  ready: 'Ready',
  parked: 'Parked',
  done: 'Done',
  closed: 'Closed',
}

export const actions = {
  add: 'Task created',
  update: 'Progress',
  log: 'Activity logged',
  checkpoint: 'Checkpoint',
  decision: 'Decision',
  wait: 'Wait recorded',
  resume: 'Resumed',
  'assign-human': 'Decision requested',
  'redirect-decision': 'Decision redirected',
  'withdraw-decision': 'Decision withdrawn',
  decide: 'Decision recorded',
  done: 'Completed',
  outcome: 'Outcomes',
  park: 'Parked',
  unpark: 'Returned to Ready',
  transfer: 'Transferred',
  'source-event': 'Source update',
}

const activityIcons = {
  add: Plus, start: Play, update: PencilLine, wait: Clock, resume: RotateCcw,
  done: Check, 'assign-human': CircleQuestionMark, decide: Diamond,
  'redirect-decision': CornerUpRight, 'withdraw-decision': RotateCcw,
  park: Pause, unpark: RotateCcw, transfer: CornerUpRight,
  'source-event': ArrowUpRight, log: MessageSquareText,
}

const activityAudits = {
  'edit-task-details': ['Ticket details edited', PencilLine],
  'move-project': ['Ticket moved to another project', CornerUpRight],
  'checklist-add': ['Checklist step added', ListChecks],
  'checklist-start': ['Checklist step started', ListChecks],
  'checklist-complete': ['Checklist step completed', ListChecks],
  'checklist-skip': ['Checklist step skipped', ListChecks],
  'checklist-cancel': ['Checklist step canceled', ListChecks],
  'checklist-rename': ['Checklist step renamed', ListChecks],
  'checklist-reopen': ['Checklist step reopened', ListChecks],
  'checklist-remove': ['Checklist step removed', ListChecks],
  'priority-change': ['Priority changed', Flag],
  'milestone-save': ['Milestone saved', Flag],
  'tag-add': ['Tag added', Tags],
  'tag-remove': ['Tag removed', Tags],
  'source-attach': ['Source attached', Link2],
  'reference-add': ['Reference added', Link2],
  'reference-relabel': ['Reference relabeled', Link2],
  'worker-delegate': ['Worker assigned', Users],
  'worker-start': ['Worker started', Play],
}

const workMarks = {
  'pull-opened': ['Pull request opened', GitPullRequest],
  'pull-review': ['GitHub review', FileCheck],
  'pull-merged': ['Pull request merged', GitMerge],
  'pull-closed': ['Pull request closed without merge', GitPullRequestClosed],
  'merge-review': ['Local merge reviewed', FileCheck],
  'local-merge': ['Merged locally', GitMerge],
  'release-released': ['Deployed', Rocket],
  'release-fix_forward': ['Deployment needs repair', TriangleAlert],
  'release-rolled_back': ['Deployment rolled back', Undo2],
  'release-rollback_failed': ['Deployment rollback failed', TriangleAlert],
  'release-rejected': ['Deployment rejected', Ban],
}

export function pullActivityKind(event) {
  const { context } = event
  const githubLog = event.action === 'log' && context?.extension === 'github-events'
  if (githubLog && context.github_event === 'pull-merged') return 'pull-merged'
  if (githubLog && context.github_event === 'deployed') return 'release-released'
  if ((!githubLog && event.action !== 'source-event') || context?.source_kind !== 'github') return null
  if (context.event_kind?.startsWith('review-')) return 'pull-review'
  const source = event.links?.[0]?.url
  if (!context.pull_source && !/^https:\/\/github\.com\/[^/]+\/[^/]+\/pull\/[1-9]\d*\/?$/.test(source)) return null
  if (context.event_kind === 'opened') return 'pull-opened'
  if (context.event_kind === 'merged') return 'pull-merged'
  if (context.event_kind === 'closed' && context.pull_closed_without_merge === true) return 'pull-closed'
  return null
}

export function isCheckpointActivity(event) {
  return event.action === 'log' && event.context?.checkpoint === true
}

export function isDecisionActivity(event) {
  return event.action === 'decide' || (event.action === 'log' && event.context?.decision === true)
}

export function ActivityMark({ event, inline = false }) {
  const context = event.context
  let kind = event.action
  let label = event.label || 'Activity'
  let Icon = Object.hasOwn(activityIcons, event.action) ? activityIcons[event.action] : FileText

  if (context?.closure) {
    kind = 'closed'
    label = 'Closed'
    Icon = X
  } else if (context?.worker_report_id) {
    kind = 'report'
    label = 'Worker report'
    Icon = ClipboardList
  } else if (context?.worker_disposition_id) {
    kind = 'report'
    label = 'Worker report disposition'
    Icon = ClipboardList
  } else if (event.action === 'log' && isDecisionActivity(event)) {
    kind = 'decide'
    label = actions.decision
    Icon = activityIcons.decide
  } else if (isCheckpointActivity(event)) {
    kind = 'checkpoint'
    label = actions.checkpoint
    Icon = Bookmark
  } else {
    const workKind = context?.work_kind || pullActivityKind(event)
    if (Object.hasOwn(workMarks, workKind)) {
      [label, Icon] = workMarks[workKind]
      kind = workKind === 'pull-review' || workKind === 'merge-review' ? 'review' : workKind
    } else if (context?.manual_review_result) {
      kind = 'review'
      label = 'Manual pull request review'
      Icon = FileCheck
    } else if (context?.stamp_verdict || context?.stamp_review) {
      kind = 'review'
      label = context.stamp_verdict ? 'Stamp review' : 'Stamp review requested'
      Icon = FileCheck
    } else if (context?.peer_correction) {
      label = 'Peer result corrected'
    } else if (context?.peer_ask_ticket && (event.action === 'log' || event.action === 'update')) {
      label = 'Peer request updated'
      Icon = MessagesSquare
    } else if (context?.ownership_action) {
      Icon = CornerUpRight
    } else if (Object.hasOwn(activityAudits, context?.audit?.action)) {
      [label, Icon] = activityAudits[context.audit.action]
    }
  }

  const Mark = inline ? InlineMedia : 'span'
  return (
    <Mark className={`activity-mark ${kind}`} role="img" aria-label={label} title={label}>
      <Icon size={14} aria-hidden="true" focusable="false" />
    </Mark>
  )
}

export function taskLabel(id, reference) {
  return reference || (typeof id === 'string' ? id : `T-${id}`)
}

export function taskHref(id, reference) {
  const anchor = reference && (id == null || !reference.startsWith('T-')) ? reference : id
  return `#task-${anchor}`
}

export function schedulesHref(project, allProjects = false) {
  return '#' + new URLSearchParams({ schedules: '', ...(allProjects ? { scope: 'all' } : project && { project }) })
}

export function scheduleHref(id, project, allProjects = false) {
  const params = allProjects ? { scope: 'all' } : project ? { project } : null
  return `#schedule-${id}${params ? '?' + new URLSearchParams(params) : ''}`
}

export function scheduleDetailHref(schedule, project, allProjects = false) {
  if (!schedule.ticket) return scheduleHref(schedule.id, project, allProjects)
  const params = new URLSearchParams({
    view: 'schedule', ...(allProjects ? { scope: 'all' } : project && { project }),
  })
  return `${taskHref(schedule.ticket)}?${params}`
}

export function ownerHref(owner, section, project) {
  return `#${new URLSearchParams({ dri: owner, ...(section && { section }),
    ...(project === 'all' ? { scope: 'all' } : project && { project }) })}`
}

export function eventHref(id) {
  return `#event-${id}-log`
}

export function notificationLogFilters(fragment) {
  const [route, query] = fragment.split('?', 2)
  if (route !== 'notifications-log') return null
  const entries = new URLSearchParams(query)
  const project = entries.get('project') || undefined
  const scope = entries.get('scope')
  const state = entries.get('status') ?? 'all'
  const kind = entries.get('kind') ?? ''
  const agent = entries.get('agent') ?? ''
  if (entries.size !== new Set(entries.keys()).size || [...entries.keys()].some(
    key => !['project', 'scope', 'status', 'kind', 'agent'].includes(key))
    || (project && !/^[A-Z][A-Z0-9]{0,7}$/.test(project))
    || (scope && (scope !== 'all' || project))
    || !['all', 'pending', 'history'].includes(state)
    || !['', 'ready', 'merge', 'wake'].includes(kind)
    || (agent && !/^group:(?:team|reports:[^\s]{1,160})$/.test(agent)
      && !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(agent))) return null
  return { project, state, kind, agent, ...(scope === 'all' && { allProjects: true }) }
}

export function signInHref(target) {
  const login = './auth/login'
  const returnTo = typeof target === 'string' ? legacyLocation(target) : target
  return returnTo ? `${login}?return_to=${encodeURIComponent(routeAddress(returnTo))}` : login
}

export function useSignInHref(fallback) {
  const board = useBoardLocation()
  return signInHref(board && board.route !== 'not-found' ? board.location : fallback)
}

export function Timestamp({ at, showDate = true, compact = false }) {
  const { formatTimestamp, formatCompactTimestamp } = useTimeZone()
  if (compact) return <time dateTime={at} title={at}>{formatCompactTimestamp(at)}</time>
  return <time dateTime={at} title={showDate ? undefined : formatTimestamp(at)}>{formatTimestamp(at, showDate)}</time>
}

export function RecordedActivity({ activity }) {
  if (!activity) return null
  return (
    <p className="last-activity">
      Last activity <BoardLink href={eventHref(activity.id)}><ReportTime at={activity.at} linked /></BoardLink>
    </p>
  )
}

const workerStates = {
  planned: 'Planned',
  running: 'Running',
  start_unconfirmed: 'Start unconfirmed',
  reported: 'Reported',
  collected: 'Collected',
  stopped: 'Stopped',
}

export function WorkerResult({ result }) {
  if (result !== 'blocked' && result !== 'completed') return null
  return <span className="worker-result">{result === 'blocked' ? 'Blocked' : 'Completed'}</span>
}

export function WorkerRunState({ run, showResult = true }) {
  const state = run.execution_state ?? (run.status === 'running' ? 'start_unconfirmed' : run.status)
  const role = { build: 'Build', review: 'Review' }[run.role] || run.role
  return <span>{role} · {workerStates[state] || 'Unknown'}{showResult && run.result && <> · <WorkerResult result={run.result} /></>}</span>
}

function workerRunTimes(run) {
  return [
    ['Assigned', run.assigned_at],
    [run.execution_state === 'start_unconfirmed' ? 'Recorded start time' : 'Started', run.started_at],
    ['Reported', run.reported_at],
    [run.status === 'stopped' ? 'Stopped' : 'Collected', run.finalized_at],
  ]
}

export function WorkerRunSummaryTime({ run }) {
  let latest
  if (run.status === 'collected' && run.finalized_at) latest = ['Collected', run.finalized_at]
  else if (run.last_activity_at) latest = ['Last activity', run.last_activity_at]
  else latest = workerRunTimes(run).findLast(([, at]) => at)
  if (!latest?.[1]) return null
  const [label, at] = latest
  const stage = workerStates[run.execution_state ?? run.status] === label ? '' : `${label} `
  return <span className="worker-run-summary-time"> · {stage}<ReportTime at={at} linked showSeconds /></span>
}

export function WorkerRunTiming({ run, showSeconds }) {
  const times = workerRunTimes(run).filter(([, at]) => at)
  const collected = run.status === 'collected' && run.finalized_at
  if (!collected && run.last_activity_at && !times.some(([, at]) => at === run.last_activity_at)) {
    times.push(['Last activity', run.last_activity_at])
  }
  if (!times.length) return null
  return (
    <p className="worker-times">
      {times.map(([label, at]) => <span key={label}>{label} <ReportTime at={at} label={label} showSeconds={showSeconds} /></span>)}
    </p>
  )
}

export function WorkerAssignment({ run, empty = null }) {
  const effort = run.effort?.trim()
  const hasBrief = Boolean(run.brief?.trim())
  const session = URL.canParse(run.session_url) ? new URL(run.session_url) : null
  const sessionLink = session && ['https:', 'http:'].includes(session.protocol) &&
    !session.username && !session.password && <a href={session.href} rel="noreferrer">Open session</a>
  const details = [
    ['Planned model', run.planned_model?.trim()],
    ['Planned runtime', run.planned_runtime?.trim()],
    ['Recorded model', run.model?.trim()],
    ['Recorded runtime', run.runtime?.trim()],
    ['Session ID', run.session_id?.trim()],
    ['Session', sessionLink],
  ].filter(([, value]) => value)
  if (!effort && !hasBrief && !details.length) return empty
  return (
    <div className="worker-assignment">
      {effort && <p><strong>Assigned effort</strong> · {effort}</p>}
      {details.length > 0 && <dl className="worker-assignment-details">
        {details.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>}
      {hasBrief && <Markdown text={run.brief} />}
    </div>
  )
}

export function Status({ state, stage, stageOnly = false }) {
  const review = stage === 'agent_review'
  const staged = (review || stage === 'implementation') && ['ready', 'in_progress', 'waiting', 'parked', 'human_review'].includes(state)
  if (stageOnly && !staged) return null
  let label = states[state] || state
  if (staged) {
    const name = review ? 'Agent review' : 'Implementation'
    if (state === 'in_progress') label = review ? 'Reviewing' : 'Implementing'
    else if (stageOnly) label = name
    else if (state === 'ready' && review) label = 'Ready for agent review'
    else label = `${label} · ${name}`
  }
  return <span className={`status ${state}`}>{label}</span>
}

export function taskState(task) {
  return task.display_state || (task.context?.closure ? 'closed' : task.state)
}

export function LastReported({ task, showWatcher = false }) {
  if (taskState(task) !== 'in_progress') return null
  const report = task.reported_progress
  return <span className="last-activity">
    {report?.id && report.at
      ? <>Last reported <BoardLink href={eventHref(report.id)}><ReportTime at={report.at} linked /></BoardLink></>
      : 'Last reported unknown'}
    {showWatcher && task.local_watcher === 'ready_only' && <> · Watcher handles Ready asks only</>}
    {showWatcher && task.local_watcher === 'off' && <> · Automatic follow-up off</>}
  </span>
}

export function TaskPriority({ priority, short = false, visuallyHideNormal = false }) {
  const name = priority === 'high' ? 'High' : priority === 'low' ? 'Low' : 'Normal'
  const label = `Priority ${name}`
  if (visuallyHideNormal && name === 'Normal') return <span className="report-priority-accessible">{label}</span>
  if (short) return <span className="task-priority"><span className="report-priority-accessible">Priority </span>{name}</span>
  return <span className="task-priority">{label}</span>
}

export function DriWorkStatus({ inProgress, compact = false }) {
  if (!inProgress) return null
  if (compact) return <InlineMedia className="dri-work-status dri-work-status-compact" role="img" aria-label="Tasks in progress" />
  return <span className="dri-task-state"><InlineMedia className="dri-work-status" aria-hidden="true" />Tasks in progress</span>
}

export function BoardMark() {
  return (
    <svg className="brand-mark" aria-hidden="true" viewBox="0 0 32 32" fill="none" strokeLinecap="round">
      <rect x="1" y="1" width="30" height="30" rx="7" fill="var(--project-accent, var(--green))" />
      <path d="M8 9h16M8 15h12M8 21h6" stroke="var(--paper)" strokeWidth="2.6" strokeOpacity=".85" />
      <path d="m18 22 3 3 5-7" stroke="var(--paper)" strokeWidth="2.8" strokeLinejoin="round" />
    </svg>
  )
}

export function BoardBrand({ href, branding = defaultSiteBranding }) {
  return (
    <BoardLink className="brand" href={href}>
      <BoardMark />
      <span className="brand-copy">
        <span className="brand-name">{branding.name}</span>
        <CompactSiteCredit credit={branding.credit} />
      </span>
    </BoardLink>
  )
}

export function TaskLink({ id, title, current, reference, searchQuery, publicHref, detailHref }) {
  const anchor = taskHref(id, reference)
  const href = publicHref === undefined
    ? detailHref ?? (searchQuery ? `${anchor}?${new URLSearchParams({ 'from-search': searchQuery })}` : anchor)
    : publicHref
  const label = <><span className="ticket-id">{taskLabel(id, reference)}</span> <MarkdownInline text={title} links={false} /></>
  if (href && current != null) return <NavigationLink href={href} aria-current={current ? 'true' : undefined}>
    <NavigationLabel>{label}</NavigationLabel>
  </NavigationLink>
  return href ? <BoardLink href={href}>{label}</BoardLink>
    : <DemoUnavailable className="static-task-title">{label}</DemoUnavailable>
}

export const peerRequestLabels = {
  asked: 'Asked',
  in_progress: 'In progress',
  acknowledgment: 'Ready for acknowledgment',
  done: 'Completed',
  canceled: 'Canceled',
  superseded: 'Superseded',
  closed_without_response: 'Closed without a response',
  closed: 'Closed',
}

export function PeerRequestContext({ task, showState = true, workflowStatusShown = false }) {
  if (task.peer_request) {
    const { phase, source_id: sourceId, source_key: sourceKey } = task.peer_request
    const state = taskState(task)
    const workflowLabel = states[state] || state
    const label = phase === 'in_progress' ? workflowLabel : peerRequestLabels[phase]
    const showLabel = showState && (!workflowStatusShown || label !== workflowLabel)
    return (
      <p className="event-meta">
        {showLabel && <strong>{label}</strong>}
        <span>Request for <TaskLink id={sourceId} reference={sourceKey} /></span>
      </p>
    )
  }
  const linked = !task.context?.blocked_by && task.context?.peer_ask_ticket
  return linked ? <p className="event-meta">Peer request <TaskLink reference={linked} /></p> : null
}

export function HiddenPeerRequests({ onClear }) {
  return (
    <div className="hidden-peer-requests">
      <span>Peer requests hidden</span>
      <button type="button" onClick={onClear}>Show peer requests</button>
    </div>
  )
}

export function ClosureReference({ context }) {
  const related = context?.closure?.related
  if (!related) return null
  return <p>Related task <TaskLink id={related} /></p>
}

export function AssigneeAvatar({ name, kind, url, large = false, inline = !large }) {
  const [failed, setFailed] = useState(null)
  const size = kind === 'agent' ? (large ? 35 : 19) : (large ? 36 : 20)
  const className = `assignee-avatar${kind === 'agent' ? ' agent-avatar' : ''}${large ? ' large' : ''}`
  const photo = url && url !== failed
  const initials = photo ? null : name.trim().split(/\s+/).slice(0, 2).map(word => Array.from(word)[0]).join('').toUpperCase()
  const avatar = photo
    ? <img className={className} src={url} width={size} height={size} alt="" onError={() => setFailed(url)} />
    : <span className={`${className} initials`} aria-hidden="true">{initials}</span>
  return inline ? <InlineMedia className="inline-avatar">{avatar}</InlineMedia> : avatar
}

export function profileName(key, profile) {
  const kind = /^raft:(agent|human):[a-f0-9-]{36}$/i.exec(key || '')?.[1]
  const name = [profile?.name, profile?.username].find(value => value && (!kind || value !== key))
  return name || (kind ? `Raft ${kind.toLowerCase()}` : key)
}

export function InlineProfile({ name, kind, avatarUrl, href, showAvatar = true, className, nameClassName }) {
  const label = nameClassName ? <span className={nameClassName} title={name}>{name}</span> : name
  return <span className={className ? `inline-profile ${className}` : 'inline-profile'}>
    {showAvatar && <AssigneeAvatar name={name} kind={kind} url={avatarUrl} />}
    {href ? <BoardLink href={href}>{label}</BoardLink> : label}
  </span>
}

export function Assignee({ task, compact = false }) {
  if (!task.dri) return <span className="assignee">Unassigned</span>
  const profile = task.dri_profile
  const name = profileName(task.dri, profile)
  const project = task.key?.split('-')[0] || 'T'
  return (
    <span className="assignee">
      <span className="assignee-label">
        {!compact && 'Owner '}
        <InlineProfile name={name} kind={profile?.kind} avatarUrl={profile?.avatar_url} href={ownerHref(task.dri, undefined, project)} />
        {!compact && profile?.role && <span className="assignee-full-role"> · {profile.role}</span>}
        {!compact && profile?.short_role && <span className="assignee-short-role"> · {profile.short_role}</span>}
      </span>
    </span>
  )
}

export function Dependency({ task, publicPreview = false, showTriggerLabel = true }) {
  const trigger = task.wait_trigger
  const triggerLabel = waitTriggerLabel(trigger)
  if (trigger?.kind === 'unavailable') return <span>{triggerLabel}</span>
  const tickets = task.blockers?.tickets ?? (trigger?.source ? [trigger.source] : null)
  if (tickets) {
    return (
      <span>
        {showTriggerLabel && (triggerLabel ? <><strong>{triggerLabel}</strong> · </> : 'Blocked by ')}{tickets.map((ticket, index) => (
          <React.Fragment key={index}>
            {index > 0 && ' → '}
            {publicPreview ? <DemoUnavailable as="strong">{taskLabel(ticket.id, ticket.key)}</DemoUnavailable>
              : <BoardLink href={taskHref(ticket.id, ticket.key)}>{taskLabel(ticket.id, ticket.key)}</BoardLink>}
            {ticket.state && ` (${states[ticket.state]})`}
            {!publicPreview && ticket.state === 'in_progress' && <> · <LastReported task={ticket} /></>}
          </React.Fragment>
        ))}
        {task.blockers?.cycle != null && <strong> · Existing dependency cycle</strong>}
        {trigger?.step && <span className="wait-trigger-condition">Step {trigger.step.position}. {trigger.step.label}</span>}
        {trigger?.condition && <span className="wait-trigger-condition">{trigger.condition}</span>}
      </span>
    )
  }
  if (!task.waiting_on) return null
  if (triggerLabel) return <span>{triggerLabel} · <strong>{task.waiting_on}</strong></span>
  return <span>{waitLabel(task)} <strong>{profileName(task.waiting_on, task.waiting_profile)}</strong></span>
}

export function addFilterName(filters, key, profile) {
  if (!key) return
  const name = profileName(key, profile)
  const label = profile?.username && profile.username !== key && name !== profile.username
    ? `${name} (@${profile.username})`
    : name
  let available = label
  for (let index = 2; filters.has(available) && filters.get(available) !== key; index += 1) {
    available = `${label} ${index}`
  }
  filters.set(available, key)
}

function decodePath(pathname) {
  try {
    return decodeURIComponent(pathname)
  } catch {
    return pathname
  }
}

const githubSourceLabels = new Map([
  ['open', 'Open'], ['draft', 'Draft'], ['closed', 'Closed'], ['merged', 'Merged'],
])

function GitHubSourceStatus({ id, snapshot }) {
  if (!snapshot) return null
  const label = githubSourceLabels.get(snapshot.state)
  const text = !label ? 'Status unavailable' : snapshot.stale ? `Last seen ${label.toLowerCase()}` : label
  return <span id={id} className="github-source-status">{text}</span>
}

const legacyTicketSourceKinds = new Map([
  ['github.com', 'github'],
  ['app.raft.build', 'raft'],
  ['raft.build', 'raft'],
  ['stamp.build', 'stamp'],
])

const ticketSourceMarkLabels = new Map([
  ['github', 'GitHub source'],
  ['raft', 'Raft source'],
  ['slack', 'Slack source'],
  ['stamp', 'Stamp source'],
  ['taskboard', 'Taskboard source'],
])

function TicketSourceMark({ url, local, icon }) {
  const protocol = url?.protocol
  let kind
  if (protocol === 'slack:') kind = icon ?? 'slack'
  if (protocol === 'https:' || protocol === 'http:') kind = icon ?? legacyTicketSourceKinds.get(url.hostname)
  const name = ticketSourceMarkLabels.get(kind)
  if (name) return <span className="ticket-source-mark report-project-mark" data-kind={kind} role="img" aria-label={name} />
  const Icon = local ? FileText : Link2
  return <span className="ticket-source-mark" role="img" aria-label={local ? 'Local file source' : 'Link source'}>
    <Icon size={16} aria-hidden="true" />
  </span>
}

export function EvidenceLinks({ links, label = 'Evidence', ticketSources = false }) {
  const listId = useId()
  if (!links?.length) return null
  const board = typeof window === 'undefined' ? null : new URL('./', document.baseURI)
  return (
    <ul className={ticketSources ? 'evidence-links ticket-source-list' : 'evidence-links'} aria-label={label} role="list">
      {links.map((link, index) => {
        const { label, url } = link
        const statusId = link.github ? `${listId}-github-${index}` : undefined
        const key = link.row_key ?? index
        if (link.unavailable || !url) return (
          <li key={key}>
            {ticketSources && <TicketSourceMark local />}{label} <span className="evidence-unavailable">(local file)</span>
          </li>
        )
        const parsed = URL.canParse(url) ? new URL(url) : null
        const protocol = parsed?.protocol
        const supported = protocol === 'http:' || protocol === 'https:' || protocol === 'file:' ||
          (ticketSources && protocol === 'slack:') ||
          (!parsed && markdownHref(url))
        const preview = protocol === 'file:' && /^\.\/api\/v1\/local-evidence\/[1-9]\d*\/\d+$/.test(link.preview_url)
          ? link.preview_url
          : null
        const linkLabel = supported ? evidenceLinkLabel(url, label, { generated: link.generated, board }) : label || url
        return (
          <li key={key}>
            {ticketSources && <TicketSourceMark url={parsed} local={protocol === 'file:'} icon={link.icon} />}
            {supported ? <BoardLink href={url} aria-describedby={statusId}>{linkLabel}</BoardLink>
              : <span>{label} {url}</span>}
            <GitHubSourceStatus id={statusId} snapshot={link.github} />
            {protocol === 'file:' && (
              <details className="path-disclosure">
                <summary aria-label={`Show local path for ${label}`}>Local path</summary>
                <code>{parsed.host ? `//${parsed.host}` : ''}{decodePath(parsed.pathname)}</code>
              </details>
            )}
            {preview && <LocalEvidencePreview key={preview} href={preview} label={label} />}
          </li>
        )
      })}
    </ul>
  )
}

function LocalEvidencePreview({ href, label }) {
  const [status, setStatus] = useState('closed')
  const expanded = status !== 'closed'
  const action = expanded ? 'Hide preview' : 'Preview image'

  return (
    <>
      <button className="evidence-preview-button" type="button" aria-expanded={expanded}
        aria-label={`${action} for ${label}`} onClick={() => setStatus(expanded ? 'closed' : 'loading')}>
        {action}
      </button>
      {expanded && (
        <div className="evidence-preview">
          {status !== 'unavailable' && <img src={href} alt={label} referrerPolicy="no-referrer"
            onLoad={() => setStatus('loaded')} onError={() => setStatus('unavailable')} />}
          <p role="status">
            {status === 'loading' && 'Loading image…'}
            {status === 'unavailable' && 'Preview unavailable. Open the file using its local path.'}
          </p>
        </div>
      )}
    </>
  )
}

export function Options({ options }) {
  return options?.length ? (
    <ul className="context-list" aria-label="Decision options">
      {options.map((option, index) => <li key={index}><MarkdownInline text={option} /></li>)}
    </ul>
  ) : null
}

const checklistOutcomes = {
  skipped: [CornerUpRight, 'Skipped'],
  canceled: [Ban, 'Canceled'],
}

export function checklistProgressText(task) {
  const parts = [`${task.checklist_completed} of ${task.checklist_total} complete`]
  if (task.checklist_skipped) parts.push(`${task.checklist_skipped} skipped`)
  if (task.checklist_canceled) parts.push(`${task.checklist_canceled} canceled`)
  return parts.join(', ')
}

export function ChecklistSteps({ steps, relatedTasks, editStep, showMissingTimes = false }) {
  return (
    <ol className="context-list checklist-steps" role="list">
      {steps.map(step => {
        const outcome = Object.hasOwn(checklistOutcomes, step.outcome) ? checklistOutcomes[step.outcome] : null
        const [Icon, status] = outcome ?? (step.checked ? [Check, 'Complete'] : step.started_at ? [Play, 'In progress'] : [Circle, 'Pending'])
        return (
          <li className="checklist-step" key={step.position}>
            <span className="checklist-step-mark" role="img" aria-label={status}>
              <Icon size={14} aria-hidden="true" focusable="false" />
            </span>
            <span className="checklist-step-number">{step.position}</span>
            <span className="checklist-step-copy">
              <MarkdownInline text={step.label} relatedTasks={relatedTasks} />
              {step.started_at && <small className="checklist-step-history">
                <span aria-hidden="true"> · </span>Started <ReportTime at={step.started_at} />
                {step.started_by && <> by {profileName(step.started_by, { name: step.started_by_name })}</>}
              </small>}
              {step.completed_at && <small className="checklist-step-history">
                <span aria-hidden="true"> · </span>Completed <ReportTime at={step.completed_at} />
                {step.completed_by && <> by {profileName(step.completed_by, { name: step.completed_by_name })}</>}
              </small>}
              {outcome && <small className="checklist-step-history">
                <span aria-hidden="true"> · </span>{status}
                {step.resolved_at && <> <ReportTime at={step.resolved_at} /></>}
                {step.resolved_by && <> by {profileName(step.resolved_by, { name: step.resolved_by_name })}</>}
              </small>}
              {showMissingTimes && Boolean(step.checked) && !step.completed_at &&
                <small className="checklist-step-history">Completion time was not recorded.</small>}
            </span>
            {editStep?.(step)}
          </li>
        )
      })}
    </ol>
  )
}

export function ReminderWhen({ context, className }) {
  if (context?.review_after) {
    return <p className={className}>Review on or after <time dateTime={context.review_after}>{context.review_after}</time></p>
  }
  if (context?.defer_until) {
    const at = context.defer_until
    const { formatDay, formatClock } = browserTimeZoneFormatters
    return <p className={className}>{context.wait_kind === 'external' ? 'Recheck at' : 'Deferred until'}{' '}
      <time dateTime={at}>{formatDay(at)} {formatClock(at)}</time></p>
  }
  return null
}

export const goalHealthLabels = {
  on_track: 'On track', at_risk: 'At risk', overdue: 'Overdue', pending_done: 'Pending Done', unassessed: 'Not assessed',
}
export const pendingDoneExplanation = 'The Goal owner still needs to review the outcome.'

export function GoalAssessmentDetails({ assessment }) {
  if (!assessment) return null
  return <dl className="goal-assessment-details">
    <div><dt>Assessment</dt><dd>{goalHealthLabels[assessment.status]}</dd></div>
    <div><dt>Reason</dt><dd>{assessment.reason}</dd></div>
    <div><dt>Next action</dt><dd>{assessment.next_action}</dd></div>
  </dl>
}

export function OutcomeNote({ event, headline, withEvidence = true, choiceShown = false,
  waitShown = false, disclosure, disclosureLabel = 'Details', disclosureOpen = false }) {
  const context = event.context || {}
  const expandedDecision = hasExpandedDecisionText(event)
  const answer = expandedDecision ? event.note : null
  const text = expandedDecision ? event.details
    : headline == null ? event.details ?? event.note : activityExtraText(event, headline)
  const dependency = (event.wait_trigger || event.waiting_on || event.blockers) && !waitShown
  const choice = !choiceShown && context.choice
  const evidence = withEvidence && event.links?.length > 0
  if (!answer && !text && !dependency && !choice && !evidence && !context.decision_reason &&
    !context.review_after && !context.defer_until && !context.choices?.length && !context.request_event_id &&
    !context.goal_assessment) return null

  const body = (
    <div className="event-body">
      {answer && <Markdown text={answer} relatedTasks={event.related_tasks} />}
      {text && <Markdown text={text} relatedTasks={event.related_tasks} />}
      <GoalAssessmentDetails assessment={context.goal_assessment} />
      {dependency && <p><Dependency task={event} /></p>}
      {choice && <p>Selected <strong><MarkdownInline text={choice} /></strong></p>}
      {context.decision_reason && <>
        <p><strong>Reason</strong></p>
        <Markdown text={context.decision_reason} relatedTasks={event.related_tasks} />
      </>}
      {context.wait_override_reason && <p>Override reason · <MarkdownInline text={context.wait_override_reason} /></p>}
      <ReminderWhen context={context} />
      <Options options={context.choices} />
      {context.request_event_id && (
        <p><BoardLink href={eventHref(context.request_event_id)}>Decision request</BoardLink></p>
      )}
      {evidence && <EvidenceLinks links={event.links} />}
    </div>
  )
  return disclosure ? <details className={disclosure} open={disclosureOpen}><summary>{disclosureLabel}</summary>{body}</details> : body
}

// A successful retry can remove its button. Restore focus only if the user
// hasn't moved it elsewhere while the section was loading.
export function useSectionRetry(resource, returnFocus) {
  const heading = useRef(null)
  const opener = useRef(null)
  useLayoutEffect(() => {
    if (resource.pending || !opener.current) return
    if (!opener.current.isConnected && document.activeElement === document.body) {
      (heading.current || returnFocus?.current)?.focus({ preventScroll: true })
    }
    opener.current = null
  }, [resource.pending, returnFocus])
  function retry() {
    opener.current = document.activeElement
    resource.retry()
  }
  return { heading, retry }
}

export function ResourceStatus({ resource, label }) {
  const outage = useContext(BoardOutageContext)
  const error = resource.error ?? resource.retryError
  if (outage && (isBackendError(error) || (!error && resource.pending))) {
    return resource.data == null ? <ReadPlaceholder label={label} /> : null
  }
  if (!error) {
    return resource.pending && !resource.loadingMore && resource.data === undefined
      ? <p data-section-loading="" className="section-message section-loading" role="status">
        <InlineMedia><LoaderCircle size={14} aria-hidden="true" /></InlineMedia>{' '}Loading {label}…
      </p> : null
  }
  return (
    <div className="section-message" role="status">
      <p>Unable to load {label}. {error.message}</p>
      <button type="button" aria-disabled={resource.pending || undefined}
        onClick={resource.pending ? undefined : resource.retry}>Retry</button>
    </div>
  )
}

export function RetainedReadStatus({ message, failed, pending, retry, retryLabel, children }) {
  return (
    <div className="retained-read-status">
      <span aria-hidden="true">{message}</span>
      <span role="status">{failed ? message : children}</span>
      <button type="button" aria-hidden="true" disabled>Retry</button>
      {failed && <button type="button" aria-label={retryLabel} aria-disabled={pending || undefined}
        onClick={pending ? undefined : retry}>Retry</button>}
    </div>
  )
}

export function olderVersionCount(cursor) {
  // Version histories using this helper are immutable, consecutive, and start at 1.
  return Number.isSafeInteger(cursor) ? cursor - 1 : null
}

export function LoadMore({ page, label, exactRemaining, remainingCount, onActivate }) {
  const outage = useContext(BoardOutageContext)
  const keyboardButton = useRef(null)
  const announcement = useRef(null)
  const hasMore = page.data?.next_cursor != null
  const completed = page.appended || page.finished
  const moreError = page.moreError ?? page.retryMoreError
  const unavailable = outage && isBackendError(moreError)
  useEffect(() => {
    const button = keyboardButton.current
    if (!button || page.pending || page.moreError) return
    keyboardButton.current = null
    // Some lists move focus to an appended row on completion. Supply a fallback
    // for other lists when keyboard focus would otherwise return to the document.
    if (page.appended && !hasMore && !button.isConnected && document.activeElement === document.body) {
      announcement.current?.focus()
    }
  }, [hasMore, page.appended, page.moreError, page.pending])
  if (!hasMore && !completed) return null

  const failed = moreError && !unavailable
  const action = unavailable || page.pending ? null : failed ? page.retry : page.loadMore
  const capped = remainingCount === 10
  const exact = Number.isSafeInteger(remainingCount) && remainingCount < 10 ? remainingCount : exactRemaining
  const count = Number.isSafeInteger(exact) && exact > 0 && exact <= page.moreLimit ? exact : null
  const verb = count ? `Load ${count} more` : 'Load more'
  const actionLabel = capped ? `${verb} ${label} (at least 10 remaining)` : `${verb} ${label}`
  const status = failed ? `Unable to load more ${label}. ${failed.message}`
    : page.loadingMore ? `Loading more ${label}…`
    : completed ? `Finished loading ${label}.` : ''
  return (
    <div className="list-continuation">
      {hasMore && <button type="button" aria-label={failed ? `Retry loading more ${label}` : actionLabel}
        aria-disabled={!action}
        onBlur={event => {
          if (event.relatedTarget && event.relatedTarget !== document.body) keyboardButton.current = null
        }}
        onClick={action ? event => {
          keyboardButton.current = event.detail === 0 ? event.currentTarget : null
          onActivate?.(event)
          action()
        } : undefined}>
        {failed ? 'Retry' : <>{verb}{capped && <> <span className="continuation-count" aria-hidden="true">10+</span></>}</>}
      </button>}
      {unavailable && <ReadPlaceholder label={`More ${label}`} compact />}
      <p ref={announcement} role="status" tabIndex={completed && !hasMore ? -1 : undefined}
        className={failed ? undefined : 'continuation-status visually-hidden'}>{status}</p>
    </div>
  )
}
