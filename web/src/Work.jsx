import { useReportingLines } from './ReportingLines.jsx'
import { groupChoices, groupValue } from './driGroups.js'
import StillWorking from './StillWorking.jsx'
import TicketAttachments from './TicketAttachments.jsx'
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { BackLink, BoardLink, NavigationLabel, NavigationLink, useBoardLocation, useContentTitle } from './BoardNavigation.jsx'
import { evidenceLinkLabel, markdownHref } from './sourceLinks.js'
import { ListFilter } from 'lucide-react'
import { isBackendError } from './boardAvailability.js'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { ActivityDate } from './Overview.jsx'
import { entryHref, StagedWork, TicketKnowledgeLinks } from './Knowledge.jsx'
import { AttentionRequestRows, useAttentionRequestsPage } from './AttentionRequests.jsx'
import DecisionAnswerReceipt from './DecisionAnswerReceipt.jsx'
import DecisionForm, { LinkedDecision, mayAnswer, QuestionPrompt } from './DecisionForm.jsx'
import InboxReceiptActions, { QuestionInboxReads, askInboxReturnHref, decisionsHref, readAskInboxPass } from './InboxReceiptActions.jsx'
import { WorkflowPrompt } from './FieldGuidance.jsx'
import { MergeQueue } from './MergeQueue.jsx'
import ReportGoalHealth from './ReportGoalHealth.jsx'
import { RecordGraph, DetailRelationships, recordGraphHref, useTicketRelationships } from './RecordGraph.jsx'
import RecordHistory, { historyHref } from './RecordHistory.jsx'
import RecordFeedback from './RecordFeedback.jsx'
import { GoalReviewCadence } from './Schedules.jsx'
import RecurringRuns, { RecurringRunList } from './RecurringRuns.jsx'
import Kanban from './Kanban.jsx'
import SentAttentionRequests from './SentAttentionRequests.jsx'
import { NotificationLogEntry } from './NotificationLog.jsx'
import { agentDeliveryHref, deliveryHistoryHref } from './deliveryRoutes.js'
import { searchHref, ticketSearchParams } from './searchRoutes.js'
import TicketFields from './TicketFields.jsx'
import { WatchDeliveryButtons, ticketWatchMode } from './TicketWatchControl.jsx'
import RolloutStatus from './RolloutStatus.jsx'
import TicketRecurrence from './TicketRecurrence.jsx'
import { TaskRows } from './WorkRow.jsx'
import {
  actions, ActivityMark, addFilterName, Assignee, ChecklistSteps, ClosureReference, Dependency, EvidenceLinks, HiddenPeerRequests, InlineProfile, LoadMore, Options, OutcomeNote, PeerRequestContext, RecordedActivity, LastReported, ResourceStatus, Status,
  states, TaskLink, Timestamp, WorkerAssignment, WorkerResult, WorkerRunState, WorkerRunSummaryTime, WorkerRunTiming, checklistProgressText, eventHref, isCheckpointActivity, isDecisionActivity, profileName, pullActivityKind,
  taskHref, taskLabel, taskState, useSignInHref,
} from './shared.jsx'
import { activityHeadline, isScheduledReturn, peerReturn, ticketActivityCopy, waitLabel, waitTriggerLabel } from './workCopy.js'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { TaskWaitAge } from './WaitAge.jsx'
import { useTimeZone } from './timeZone.js'
import { ReportTime } from './ReportTime.jsx'
import { GoalDeadline } from './DriGoal.jsx'
import TicketDetailNavigation, { TicketDetailHeading, showPendingTicketNavigation, ticketDetailHref } from './TicketDetailNavigation.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import { projectFilters, projectHref } from './projectScope.js'
import { groupWatcherActivity } from './watcherActivity.js'
import PriorityCue from './PriorityCue.jsx'

import { useDropdownPosition } from './Dropdown.jsx'

const ownerOptionPrefix = 'owner:'
const layoutOptions = [{ value: 'list', label: 'List' }, { value: 'kanban', label: 'Kanban' }]
const activityPageOptions = { limit: 100, moreLimit: 20 }

function QueueStatusOptions({ selected, onChange, status, workFilter, onClearWorkFilter, closedAvailable, counts }) {
  const { popupId, trigger, popup, positionPopup } = useDropdownPosition()
  const label = [status || 'All statuses', workFilter].filter(Boolean).join(' · ')
  return <div className="queue-status-filter">
    <span>Status</span>
    <button type="button" className="queue-status-trigger" ref={trigger} popoverTarget={popupId}
      aria-label={`Status, ${label}`} onClick={() => trigger.current.focus({ preventScroll: true })}>{label}</button>
    <fieldset className="queue-status-popup" ref={popup} id={popupId} popover="auto"
      onBeforeToggle={event => { if (event.newState === 'open') positionPopup() }}>
      <legend className="visually-hidden">Task statuses</legend>
      <button type="button" aria-pressed={!status} onClick={() => onChange()}>All statuses</button>
      {workFilter && <button type="button" onClick={() => {
        trigger.current.focus({ preventScroll: true })
        onClearWorkFilter()
      }}>Clear work filter</button>}
      {Object.entries(states).filter(([key]) => key !== 'closed' || closedAvailable || selected.includes(key)).map(([key, label]) => (
        <label key={key}>
          <input type="checkbox" checked={selected.includes(key)} onChange={() => onChange(key)} />
          {label}{counts?.[key] != null ? ` (${counts[key]})` : ''}
        </label>
      ))}
    </fieldset>
  </div>
}

export function WorkQueue({ revision, overview, filters, setFilters, waitingLabel, setWaitingLabel, project, allProjects,
  layout, setLayout, phoneColumn, setPhoneColumn, kanbanNavigation, listNavigation, queueReturn, fragment = 'board',
  hideRequests, onClearHiddenRequests, listStates = [], onListStatesChange, onClearWorkFilter }) {
  const kanban = layout === 'kanban'
  const closedAvailable = overview?.counts?.closed != null
  const board = useBoardLocation()
  const routeFilters = new URLSearchParams(board?.location?.search ?? fragment.split('?', 2)[1])
  const { tag: selectedTag, ...otherFilters } = filters
  const projectTag = selectedTag?.project === project ? selectedTag?.name : undefined
  const tag = allProjects ? undefined : board ? routeFilters.get('tag') || undefined : projectTag
  const openForFeedback = board ? routeFilters.get('open_for_feedback') === 'true' : filters.open_for_feedback
  const taskFilters = { ...otherFilters, dri: filters.unassigned ? undefined : filters.dri, tag,
    open_for_feedback: openForFeedback || undefined,
    ...(hideRequests && { hide_requests: true }) }
  const readyOnly = kanban ? filters.state === 'ready' : listStates.length === 1 && listStates[0] === 'ready'
  const completedOnly = !kanban && listStates.length === 1 && listStates[0] === 'done' && routeFilters.get('order') === 'completed'
  const projectTags = useResource(project && !allProjects ? queryPath('/tags', { project }) : null, revision)
  const tagOptions = new Set(projectTags.data?.tags || [])
  if (tag) tagOptions.add(tag)
  const listFilters = {
    ...taskFilters, state: kanban ? filters.state : listStates,
    ...(allProjects ? { scope: 'all' } : { project }),
    order: readyOnly ? 'priority' : completedOnly ? 'completed' : undefined,
    include_last_activity: true,
  }
  const listScope = queryPath('/tasks', listFilters)
  const page = useLoadedPages(kanban ? null : '/tasks', listFilters, revision, {
    limit: 100, moreLimit: 20, rememberedNavigation: listNavigation,
  })
  const list = useRef(null)
  function rememberTicket(event, column) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    const link = event.target.closest('.task-row-heading > a[data-ticket-fragment]')
    if (link && queueReturn) {
      queueReturn.current = { scope: listScope, board: '#' + fragment, ticket: link.dataset.ticketFragment, column }
    }
  }
  const restoreTicketFocus = useCallback((container, fallback) => {
    const previous = queueReturn?.current
    if (!previous) return
    queueReturn.current = null
    const link = [...(container?.querySelectorAll('.task-row-heading > a') || [])]
      .find(link => link.dataset.ticketFragment === previous.ticket)
    const target = link || fallback
    target?.focus({ preventScroll: true })
    target?.scrollIntoView({ block: 'center', inline: 'nearest' })
  }, [queueReturn])
  const previous = queueReturn?.current
  const returning = previous?.scope === listScope && previous.board === '#' + fragment
    && Boolean(previous.column) === kanban
  useEffect(() => {
    if (!previous) return
    if (!returning) queueReturn.current = null
    else if (!kanban && !page.pending) restoreTicketFocus(list.current)
  }, [kanban, page.pending, previous, queueReturn, restoreTicketFocus, returning])
  const [columnPages, setColumnPages] = useState({})
  const [filtersOpen, setFiltersOpen] = useState(false)
  const updateColumn = useCallback((state, data) => {
    setColumnPages(previous => ({ ...previous, [state]: data }))
  }, [])
  const update = (name, value) => setFilters(previous => ({ ...previous, [name]: value }))
  function setRouteFilter(key, value) {
    if (value) routeFilters.set(key, value)
    else routeFilters.delete(key)
    board.navigate(routeFilters.size ? `board?${routeFilters}` : 'board', { reveal: false, preserveHash: true })
  }
  const lines = useReportingLines(allProjects ? undefined : project, revision)
  const ownerSelection = filters.dri_group ? 'group:' + filters.dri_group : filters.unassigned ? 'unassigned' : filters.dri ? ownerOptionPrefix + filters.dri : ''
  function updateOwner(event) {
    const value = event.target.value
    setFilters(previous => ({
      ...previous,
      dri_group: groupValue(value) || undefined,
      dri: value.startsWith(ownerOptionPrefix) ? value.slice(ownerOptionPrefix.length) : undefined,
      unassigned: value === 'unassigned' ? true : undefined,
    }))
  }
  const owners = new Set([...(overview?.owners || []), filters.dri].filter(Boolean))
  const waitingOn = new Map()
  for (const [key, profile] of Object.entries(overview?.owner_profiles || {})) addFilterName(waitingOn, key, profile)
  const visibleTasks = [
    ...(overview?.decisions?.items || []),
    ...(overview?.now?.items || []),
    ...(page.data?.items || []),
    ...Object.values(columnPages).filter(page => page?.project === (allProjects ? undefined : project)).flatMap(page => page.items),
  ]
  for (const task of visibleTasks) addFilterName(waitingOn, task.waiting_on, task.waiting_profile)
  const selectedOwnerProfile = visibleTasks.find(task => task.dri === filters.dri && task.dri_profile)?.dri_profile
  const otherFilterCount = [ownerSelection, filters.waiting_on, tag, hideRequests, openForFeedback].filter(Boolean).length
  const groupedStatus = filters.current_work ? 'Current work' : filters.unfinished ? 'Unfinished' : ''
  const listStatus = listStates.length > 1 ? `${listStates.length} statuses` : states[listStates[0]]
  const status = kanban ? groupedStatus || states[filters.state] : [listStatus, groupedStatus].filter(Boolean).join(' · ')
  const filterCount = otherFilterCount + Number(Boolean(status))
  const collapsedStatus = filtersOpen ? '' : status
  const otherFiltersLabel = otherFilterCount > 0
    ? `, ${otherFilterCount} more active ${otherFilterCount === 1 ? 'filter' : 'filters'}` : ''
  const stateCounts = otherFilterCount === 0 ? overview?.counts : undefined
  return (
    <div className="workspace">
      <section className="feed-section queue" aria-label="Work queue">
        <div className="queue-toolbar">
          {setLayout && <SegmentedControl className="queue-layout" label="Task view"
            value={kanban ? 'kanban' : 'list'} options={layoutOptions} onChange={setLayout} />}
          <button type="button" className="queue-filter-toggle" aria-expanded={filtersOpen} aria-controls="queue-filters"
            data-active={filterCount > 0} data-status={Boolean(collapsedStatus)}
            aria-label={collapsedStatus ? `Filters, ${collapsedStatus}${otherFiltersLabel}` : undefined}
            onClick={() => setFiltersOpen(open => !open)}>
            {collapsedStatus ? (
              <>
                <ListFilter size="1em" aria-hidden="true" />
                <span>{collapsedStatus}</span>
                {otherFilterCount > 0 && <span className="queue-filter-extra" aria-hidden="true">{`+${otherFilterCount}`}</span>}
              </>
            ) : (filterCount ? `Filters (${filterCount})` : 'Filters')}
          </button>
        </div>
        {hideRequests && <HiddenPeerRequests onClear={onClearHiddenRequests} />}
        {!allProjects && overview?.merge_queue && <div className="queue-tools">
          <MergeQueue project={project} revision={revision} />
        </div>}
        <div className="filters" id="queue-filters" data-open={filtersOpen}>
          {kanban ? <label>
            Status
            <select value={groupedStatus ? 'linked-work' : filters.state || ''} onChange={event => {
              const state = event.target.value
              setFilters(previous => ({ ...previous, state, current_work: undefined, unfinished: undefined, watching: undefined }))
            }}>
              {groupedStatus && <option value="linked-work" disabled>{groupedStatus}</option>}
              <option value="">All statuses</option>
              {Object.entries(states).filter(([key]) => key !== 'closed' || closedAvailable).map(([key, label]) => (
                <option key={key} value={key}>{label}{stateCounts?.[key] != null ? ` (${stateCounts[key]})` : ''}</option>
              ))}
            </select>
          </label> : <QueueStatusOptions selected={listStates} onChange={onListStatesChange} status={listStatus}
            workFilter={groupedStatus} onClearWorkFilter={onClearWorkFilter}
            closedAvailable={closedAvailable} counts={stateCounts} />}
          <label>
            Owner
            <select value={ownerSelection} onChange={updateOwner}>
              <option value="">All owners</option>
              <option value="unassigned">Unassigned</option>
              {groupChoices(lines.data?.items, ownerSelection).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
              {[...owners].map(owner => (
                <option key={owner} value={ownerOptionPrefix + owner}>
                  {profileName(owner, overview?.owner_profiles?.[owner] ?? (filters.dri === owner ? selectedOwnerProfile : undefined))}
                </option>
              ))}
            </select>
          </label>
          <label>
            Wait or blocker
            <input
              type="text" list="dependencies" value={waitingLabel}
              onChange={event => {
                const label = event.target.value
                setWaitingLabel(label)
                update('waiting_on', waitingOn.get(label) || label.trim())
              }}
            />
            <datalist id="dependencies">
              {[...waitingOn.keys()].sort().map(name => <option key={name} value={name} />)}
            </datalist>
          </label>
          {!allProjects && (
            <label>
              Tag
              <select value={tag || ''} onChange={event => {
                const name = event.target.value
                if (!board) {
                  update('tag', name ? { project, name } : undefined)
                  return
                }
                setRouteFilter('tag', name)
              }}>
                <option value="">All tags</option>
                {[...tagOptions].sort().map(name => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>
          )}
          <label className="queue-feedback-filter">
            <input type="checkbox" checked={Boolean(openForFeedback)} onChange={event => {
              const checked = event.target.checked
              if (!board) return update('open_for_feedback', checked || undefined)
              setRouteFilter('open_for_feedback', checked && 'true')
            }} />
            Open for feedback
          </label>
        </div>
        {kanban ? <Kanban key={allProjects ? 'all' : project} project={allProjects ? undefined : project} allProjects={allProjects}
          filters={taskFilters} revision={revision}
          closedAvailable={closedAvailable} phoneColumn={phoneColumn} setPhoneColumn={setPhoneColumn}
          counts={stateCounts} navigation={kanbanNavigation} pages={columnPages} onPage={updateColumn} onOpenTicket={rememberTicket}
          returnColumn={returning ? previous.column : undefined} onReturn={restoreTicketFocus} /> : (
          <>
            <ResourceStatus resource={page} label="the queue" />
            {page.data?.items.length === 0 && <p className="section-message" role="status">No matching tasks.</p>}
            <TaskRows items={page.data?.items} label="Work queue" compactQueue listRef={list} onClickCapture={rememberTicket} />
            <LoadMore page={page} label="tasks in the work queue" />
          </>
        )}
      </section>
    </div>
  )
}

function ActivityWait({ event, headline }) {
  if (event.action !== 'wait' || !(event.waiting_on || event.wait_trigger)) return null
  const trigger = waitTriggerLabel(event.wait_trigger)
  if (event.wait_trigger?.source) return <Dependency task={event} showTriggerLabel={!headline.startsWith(trigger)} />
  if (trigger && headline.startsWith(trigger)) return null
  const owner = profileName(event.waiting_on, event.waiting_profile)
  if (headline.toLowerCase().startsWith(`${waitLabel(event)} ${owner}`.toLowerCase())) return null
  return <Dependency task={event} />
}

function ActivityChanges({ event, expanded }) {
  const context = event.context || {}
  if (event.action === 'assign-human' && context.attention_escalation) {
    const { request_id, wait_event } = context.attention_escalation
    return (
      <p className="event-meta">
        <span>Replaced attention request {request_id}</span>
        <BoardLink href={eventHref(wait_event)}>Previous wait</BoardLink>
      </p>
    )
  }
  if (context.transition_override?.reason) {
    return (
      <details className="event-disclosure" open={expanded}>
        <summary>Override reason</summary>
        <p>{context.transition_override.reason}</p>
      </details>
    )
  }
  if (context.previous_dri !== undefined && context.next_dri !== undefined && context.previous_dri !== context.next_dri) {
    const previous = context.previous_dri ? profileName(context.previous_dri, event.previous_dri_profile) : 'Unassigned'
    const current = context.next_dri ? profileName(context.next_dri, event.next_dri_profile) : 'Unassigned'
    return <p className="event-meta activity-owner-change">From {previous} to {current}</p>
  }
  const audit = context.audit
  if (!audit) return null
  if (audit.action === 'edit-task-details') {
    const fields = ['title', 'brief'].filter(field => Object.hasOwn(audit.current || {}, field))
    if (!fields.length) return null
    return (
      <details className="event-disclosure" open={expanded}>
        <summary>What changed</summary>
        <dl className="activity-changes">
          {fields.map(field => (
            <React.Fragment key={field}>
              <dt>Previous {field}</dt><dd>{audit.previous?.[field] || 'Empty'}</dd>
              <dt>Updated {field}</dt><dd>{audit.current[field] || 'Empty'}</dd>
            </React.Fragment>
          ))}
        </dl>
      </details>
    )
  }
  if (audit.action?.startsWith('checklist-')) {
    return (
      <p className="event-meta">
        {audit.previous_label && <span>Previous wording {audit.previous_label}</span>}
        <span>{audit.label || 'Step text was not recorded.'}</span>
      </p>
    )
  }
  if (['reference-add', 'reference-relabel', 'source-attach'].includes(audit.action) && audit.label) {
    return <p className="event-meta">{audit.label}</p>
  }
  return null
}

export function EventRow({ event, permalink = false, showTask = permalink, ticketActivity = false, progression = false, intervalState, milestoneLabel,
  expanded = false, timeLabel, children }) {
  const { formatTimestamp } = useTimeZone()
  const id = permalink ? eventHref(event.id).slice(1) : undefined
  if (event.action === 'deleted') return (
    <li className="event-row ticket-event-row" id={id} tabIndex={permalink ? -1 : undefined}>
      <ActivityMark event={event} />
      <div className="ticket-event-content">
        <p className="activity-result">{event.note}</p>
        <p className="event-meta">
          <BoardLink href={historyHref(taskHref(event.task_id, event.task_key), event.id)}
            aria-label={`Deleted record at ${formatTimestamp(event.at)}`}>
            <ReportTime at={event.at} linked />
          </BoardLink>
        </p>
      </div>
    </li>
  )
  const actor = profileName(event.actor, event.actor_profile)
  const result = activityHeadline(event)
  const scheduledReturn = isScheduledReturn(event)
  const activityType = isDecisionActivity(event) ? actions.decision : isCheckpointActivity(event) ? actions.checkpoint
    : event.goal_review_completed ? 'Goal review' : null
  const timeLink = (
    <BoardLink href={eventHref(event.id)} aria-label={`Link to ${event.label.toLowerCase()} by ${actor} at ${formatTimestamp(event.at)}`}>
      {progression ? <time dateTime={event.at}>{formatTimestamp(event.at)}</time> : <ReportTime at={event.at} linked />}
    </BoardLink>
  )
  if (ticketActivity) {
    const created = progression && event.action === 'add'
    const { choice, result: visibleResult, details } = ticketActivityCopy(event, result)
    const [firstEvidence, ...additionalEvidence] = scheduledReturn ? [] : event.links || []
    return (
      <li className="event-row ticket-event-row" id={id} tabIndex={permalink ? -1 : undefined}>
        {progression ? <span className="progression-dot" data-state={event.state} data-interval={intervalState} aria-hidden="true" /> : <ActivityMark event={event} />}
        <div className="ticket-event-content">
          {progression && <div className="event-meta">{timeLink}{states[event.state] && states[event.state] !== milestoneLabel && <span>{states[event.state]}</span>}</div>}
          {!created && <p className="activity-result">
            {choice && <><MarkdownInline text={choice} relatedTasks={event.related_tasks} />{visibleResult && ' · '}</>}
            {visibleResult && <MarkdownInline text={visibleResult} relatedTasks={event.related_tasks} />}
          </p>}
          <p className="event-meta">
            {(milestoneLabel || activityType) && <span>{milestoneLabel || activityType}</span>}
            <InlineProfile className="ticket-event-actor" name={actor} kind={event.actor_profile?.kind} avatarUrl={event.actor_profile?.avatar_url} />
            <ActivityWait event={event} headline={result} />
            {!progression && timeLink}
          </p>
          {showTask && <p className="event-ticket"><TaskLink reference={event.task_key} id={event.task_id} title={event.task_title} /></p>}
          <ActivityChanges event={event} expanded={expanded} />
          <ClosureReference context={event.context} />
          <div className="ticket-event-actions">
            {firstEvidence && <EvidenceLinks links={[firstEvidence]} />}
            <OutcomeNote event={{ ...event, details: created ? '' : details, links: scheduledReturn ? event.links : additionalEvidence }}
              disclosure={progression ? undefined : 'event-disclosure'}
              disclosureLabel={scheduledReturn ? 'Previous handoff' : 'Activity details'}
              disclosureOpen={expanded}
              choiceShown={Boolean(choice)} waitShown={event.action === 'wait'} />
          </div>
          {children}
        </div>
      </li>
    )
  }
  return (
    <li className="event-row" data-event-id={event.id} id={id} tabIndex={permalink ? -1 : undefined}>
      <p className="activity-result"><ActivityMark event={event} inline /> <MarkdownInline text={result} relatedTasks={event.related_tasks} /></p>
      <p className="event-meta">
        {(milestoneLabel || activityType) && <span>{milestoneLabel || activityType}</span>}
        <span>{actor}</span>
        <ActivityWait event={event} headline={result} />
        {timeLabel}
        {timeLink}
      </p>
      {showTask && <p className="event-ticket"><TaskLink reference={event.task_key} id={event.task_id} title={event.task_title} /></p>}
      <ActivityChanges event={event} />
      <ClosureReference context={event.context} />
      {children}
      <OutcomeNote event={event} headline={result} disclosure="event-disclosure"
        disclosureLabel={scheduledReturn ? 'Previous handoff' : 'Details'}
        withEvidence={scheduledReturn} waitShown={event.action === 'wait'} />
      {!scheduledReturn && <EvidenceLinks links={event.links} />}
    </li>
  )
}

function TicketHeadingActions({ watchId, watchReference, revision, onChanged, children }) {
  const path = watchId == null ? null : `/tasks/${encodeURIComponent(watchId)}/watch`
  const state = useResource(path, revision)
  if (!path && !children) return null
  return (
    <div className="ticket-heading-actions">
      {path && <WatchDeliveryButtons key={path} path={path} reference={watchReference} mode={ticketWatchMode(state.data)}
        pending={state.pending} error={state.lastError} onRetry={state.retry} onChanged={onChanged} />}
      {children}
    </div>
  )
}

function TicketIdentity({ task, state, goalHealth }) {
  return (
    <>
      <div className="detail-owner"><Assignee task={task} /></div>
      <p className="detail-meta ticket-status-meta">
        <Status state={state} stage={task.stage} />
        <LastReported task={task} />
        <PriorityCue priority={task.priority} />
      </p>
      {goalHealth && <ReportGoalHealth label="Goal health" status={goalHealth.health_status}
        assessment={goalHealth.assessment} review={goalHealth.latest_review ?? goalHealth.assessment} />}
    </>
  )
}

function ticketProperties({ task, goal, goal_health: goalHealth, recurrence, recurring_runs: recurringRuns }, state) {
  const { defer_until, review_after, readiness } = task.context || {}
  const deferUntil = task.reminder?.at ?? defer_until
  const reviewDate = task.reminder?.date ?? review_after
  const reviewSchedule = goal?.review_schedule
  const nextReview = reviewSchedule?.next_at
  const nextRun = recurrence ? recurrence.next_at : recurringRuns?.next_at
  const reviewTime = reviewSchedule?.review_time ?? goal?.review_time
  const deferLabel = state === 'waiting' ? 'Recheck at' : 'Defer until'
  return [
    task.stage === 'agent_review' && task.return_owner_profile &&
      ['Return to', profileName(task.return_owner, task.return_owner_profile)],
    deferUntil ? [goal ? 'Explore after' : deferLabel, <Timestamp at={deferUntil} />] :
      reviewDate && ['Review date', <time dateTime={reviewDate}>{reviewDate}</time>],
    state === 'parked' && readiness?.source_key && ['Review after done',
      <><TaskLink id={readiness.source_id} reference={readiness.source_key} />. An accepted squash or explicit deferral also prompts review. Work does not restart automatically.</>],
    nextRun && ['Next run', <Timestamp at={nextRun} />],
    nextReview && ['Next Review', <Timestamp at={nextReview} />],
    (reviewSchedule || reviewTime) && ['Review schedule', <GoalReviewCadence schedule={reviewSchedule} reviewTime={reviewTime} />],
    goal && ['Exploration mode', goal.keep_exploring ? 'keep exploring' : 'explore once per day'],
    goal?.stopping_criterion && ['Stop condition', goal.stopping_criterion],
    task.eta && state !== 'closed' && ['Estimated completion', <Timestamp at={task.eta} />],
    goal?.deadline && ['Due', goalHealth?.health_status === 'pending_done'
      ? <time dateTime={goal.deadline}>{goal.deadline}</time>
      : <GoalDeadline deadline={goal.deadline} finished={state === 'done' || state === 'closed'} />],
    task.tags?.length && ['Tags', task.tags.join(', ')],
  ].filter(Boolean)
}

function TicketEventSource({ sources }) {
  const linked = sources.filter(link => link.event_source && !link.unavailable && markdownHref(link.url))
  if (!linked.length) return null
  const { url, label, generated } = linked[0]
  const board = typeof window === 'undefined' ? null : new URL('./', document.baseURI)
  return <p className="ticket-event-source">
    <span>Source event ·</span>
    <BoardLink href={url}>{evidenceLinkLabel(url, label, { generated, board })}</BoardLink>
    {linked.length > 1 && <span>+{linked.length - 1}</span>}
  </p>
}

function TicketReferences({ record, showRelated = true }) {
  return <>
    {!!record.sources.length && (
      <details open>
        <summary>Sources · {record.sources.length}</summary>
        <EvidenceLinks links={record.sources} label="Sources" ticketSources />
      </details>
    )}
    {showRelated && !!record.related_tasks?.length && (
      <section aria-label="Related tasks">
        <h3>Related tasks</h3>
        <ul className="context-list">
          {record.related_tasks.map(item => (
            <li key={item.key}>
              <BoardLink href={item.url}><span className="ticket-id">{item.key}</span> {item.title}</BoardLink>
            </li>
          ))}
        </ul>
      </section>
    )}
  </>
}

function TicketContext({ record, task, state, wide, detailed, properties, showRelated }) {
  const [open, setOpen] = useState(false)
  const rollout = record.rollout
  const content = (
    <div className="ticket-context-content">
      {wide && <h2>Ticket details</h2>}
      {wide && <TicketIdentity task={task} state={state} goalHealth={record.goal_health} />}
      {(properties.length > 0 || record.ticket_fields?.fields?.length > 0 ||
        rollout?.current) && (
        <dl className="ticket-properties">
          {properties.map(([label, value]) => (
            <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
          ))}
          <TicketFields configuration={record.ticket_fields} readOnly />
          <RolloutStatus configuration={rollout} />
        </dl>
      )}
      <RecordedActivity activity={record.last_activity} />
      <TicketReferences record={record} showRelated={showRelated} />
    </div>
  )
  if (!detailed) return <div className="ticket-context">{content}</div>
  return (
    <details className="ticket-context" open={wide || open}
      onToggle={wide ? undefined : event => setOpen(event.currentTarget.open)}>
      <summary>Ticket details</summary>
      {content}
    </details>
  )
}

const activityDisplayModes = [
  { value: 'compact', label: 'Compact' },
  { value: 'verbose', label: 'Verbose' },
]

export function RecordActivity({ id, task, activity, knowledge, children }) {
  const [mode, setMode] = useState('compact')
  const expanded = mode === 'verbose'
  const events = activity.data?.items || []
  const recurringRuns = activity.data?.recurrence_runs?.filter(run =>
    run.task_id !== task.id || run.state === 'missed' || run.state === 'skipped')
  const groups = knowledge ? events.map(event => [event]) : groupWatcherActivity(events)
  const Heading = knowledge ? 'h3' : 'h2'
  return (
    <section className="ticket-activity" aria-labelledby={`ticket-activity-${id}`}>
      <div className="ticket-activity-heading">
        <Heading id={`ticket-activity-${id}`}>Activity</Heading>
        {!knowledge && <SegmentedControl label="Activity display" value={mode} options={activityDisplayModes} onChange={setMode} />}
      </div>
      {children}
      <ResourceStatus resource={activity} label={knowledge ? 'knowledge activity' : 'task activity'} />
      {activity.data?.items.length === 0 && !recurringRuns?.length && <p className="section-message">No activity yet.</p>}
      <ol className="event-list" role="list">
        {groups.map(([latest, ...earlier]) => (
          <EventRow key={latest.id} event={latest} ticketActivity expanded={expanded}>
            {earlier.length > 0 && (
              <details className="event-disclosure watcher-event-group" open={expanded}>
                <summary>{earlier.length + 1} matching entries</summary>
                <ol className="event-list" role="list">
                  {earlier.map(event => <EventRow key={event.id} event={event} ticketActivity expanded={expanded} />)}
                </ol>
              </details>
            )}
          </EventRow>
        ))}
      </ol>
      <LoadMore page={activity} label={`activity for ${taskLabel(id, task.key)}`} />
      {recurringRuns?.length > 0 && (
        <details className="recurring-runs" open={expanded}>
          <summary>Other scheduled runs</summary>
          <RecurringRunList runs={recurringRuns} currentTaskId={task.id} showOutcome />
        </details>
      )}
    </section>
  )
}

const milestoneLabels = {
  add: 'Created', wait: 'Blocked', resume: 'Resumed', park: 'Parked', unpark: 'Returned to Ready',
  'assign-human': 'Question', reopen: 'Reopened', done: 'Completed',
}

function milestone(event) {
  const context = event.context || {}
  if (event.action === 'deleted') return
  if (event.action === 'log' && context.goal_occurrence?.startsWith('explore:')) return 'Goal Explore completed'
  if (isCheckpointActivity(event)) return 'Checkpoint'
  if (isDecisionActivity(event)) return 'Decision'
  if (event.goal_review_completed) return 'Goal review'
  if (context.ticket_feedback) return 'Feedback'
  if (context.manual_review_result || context.stamp_verdict) return 'Review verdict'
  const kind = context.work_kind || pullActivityKind(event)
  if (['pull-review', 'merge-review'].includes(kind)) return 'Review'
  if (['pull-merged', 'local-merge'].includes(kind)) return 'Merged'
  if (kind === 'release-released') return 'Deployed'
  if (kind === 'release-rolled_back') return 'Rolled back'
  return milestoneLabels[event.action]
}

export function progressionRows(items, owner) {
  const rows = []
  const seen = new Set()
  let blocked, feedback
  for (const event of [...items].sort((a, b) => Date.parse(a.at) - Date.parse(b.at) || a.id - b.id)) {
    if (seen.has(event.id)) continue
    seen.add(event.id)
    if (event.action === 'deleted') {
      blocked = feedback = undefined
      continue
    }
    let label = milestone(event)
    const last = rows.at(-1)
    if (label === 'Parked' && last?.event.state === 'parked') continue
    if (label === 'Blocked' && last?.label === 'Blocked' && last.event.note === event.note &&
      last.event.waiting_on === event.waiting_on && last.event.wait_trigger?.source?.id === event.wait_trigger?.source?.id) continue
    let source, relation
    if (label === 'Blocked') blocked = event
    if (blocked && event.action === 'resume' && label !== 'Feedback') {
      source = blocked
      relation = 'Original blocker'
    }
    if (event.state && event.state !== 'waiting') blocked = undefined
    if (label === 'Feedback' || event.action === 'decide') feedback = event
    else if (feedback && owner && event.actor === owner && (label || ['start', 'update'].includes(event.action))) {
      if (!source) {
        source = feedback
        relation = feedback.context?.ticket_feedback ? 'Previous feedback' : 'Previous decision'
      }
      feedback = undefined
      label ||= 'Owner follow-up'
    }
    if (event.action === 'start' && ['parked', 'ready', 'waiting'].includes(last?.event.state)) label ||= 'Work started'
    if (label) rows.push({ event, label, source, relation })
  }
  return rows.reverse()
}

function TicketProgression({ id, record, activity, context }) {
  const { task } = record
  const events = progressionRows(activity.data?.items || [], task.dri)
  const latest = events[0]?.event
  const nextOwner = task.waiting_on ? { key: task.key, dri: task.waiting_on, dri_profile: task.waiting_profile } : task
  const state = taskState(task)
  return (
    <div className="ticket-progression ticket-detail-layout">
      <div className="ticket-detail-work">
        <section className="detail-brief" aria-labelledby={`task-description-${id}`}>
          <h2 id={`task-description-${id}`}>Description</h2>
          {record.brief ? <Markdown text={record.brief} className="prose" relatedTasks={record.inline_related_tasks ?? record.related_tasks} />
            : <p className="section-message">No description yet.</p>}
        </section>
        <section className="ticket-activity" aria-labelledby={`ticket-progression-${id}`}>
          <h2 id={`ticket-progression-${id}`} tabIndex={-1}>Progression</h2>
          <ResourceStatus resource={activity} label="progression" />
          {activity.data && !events.length && !activity.pending && !activity.error && (
            <p className="section-message">{activity.data.next_cursor == null
              ? 'No progression recorded yet.' : 'No progression in the loaded activity.'}</p>
          )}
          {latest && <div className="progression-summary">
            <div>Latest update · <ReportTime at={latest.at} /></div>
            {state === 'waiting' ? <Dependency task={task} />
              : ['done', 'closed'].includes(state) ? states[state]
                : <>Next owner · <Assignee task={nextOwner} compact /></>}
          </div>}
          <ol className="event-list" role="list">
            {events.map(({ event, label, source, relation }, index) => (
              <EventRow key={event.id} event={event} ticketActivity progression milestoneLabel={label} intervalState={events[index + 1]?.event.state}>
                {source && <BoardLink href={eventHref(source.id)}>{relation} · {activityHeadline(source)}</BoardLink>}
              </EventRow>
            ))}
          </ol>
          <LoadMore page={activity} label={`older activity for ${taskLabel(id, record.task.key)}`} />
        </section>
      </div>
      {context}
    </div>
  )
}

export function KnowledgeRecordTools({ id, detail, revision, children }) {
  const record = detail.data
  const knowledge = record?.task?.record_kind === 'knowledge'
  const activity = useLoadedPages(knowledge ? `/tasks/${encodeURIComponent(id)}/activity` : null, {}, revision, activityPageOptions)
  if (!record) return <><ResourceStatus resource={detail} label="record details" />{children}</>
  if (!knowledge) return children
  return <>
    {children}
    <RecordActivity id={id} task={record.task} activity={activity} knowledge />
  </>
}

export function TaskDetail({ id, revision, questionRevision = revision, session, onChanged,
  preferredProject = 'T', returnHref, fromSearch, history, progression, allProjects, detailProject, detailContext,
  decisionProject, attentionRequest, decisionRequest, preview }) {
  const [checklistOpen, setChecklistOpen] = useState(true)
  const [decisionStarted, setDecisionStarted] = useState(null)
  const article = useRef(null)
  const [wide, setWide] = useState(false)
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWide(entry.contentRect.width >= 960))
    observer.observe(article.current)
    return () => observer.disconnect()
  }, [])
  const detail = useResource(`/tasks/${id}`, revision)
  const record = detail.data
  const task = record?.task
  const returned = peerReturn(task, record?.peer_relationships)
  const inlineRelatedTasks = record?.inline_related_tasks ?? record?.related_tasks
  useContentTitle(task?.title ? `${taskLabel(id, task.key)} · ${task.title}` : null)
  const knowledge = task?.record_kind === 'knowledge'
  const showProgression = progression && task && !knowledge
  const state = task && !knowledge && taskState(task)
  const summary = state === 'closed' ? 'Closure reason' : task?.summary_label
  const dependency = task && (task.wait_trigger || task.waiting_on || task.blockers)
    && <p><Dependency task={task} /></p>
  const project = typeof id === 'string' ? id.split('-')[0] : 'T'
  const taskProject = task?.key?.split('-')[0] || project
  const actorKind = session.data?.actor?.kind
  const signedIn = ['agent', 'human'].includes(actorKind)
  const sharedRead = signedIn || actorKind === 'portal'
  const canOpenGraph = Boolean(task && !knowledge && sharedRead && !preview)
  const showGraph = canOpenGraph && !history && !progression && new URLSearchParams(detailContext).get('graph') === 'true'
  const { relationships, ready: relationshipsReady, status: relationshipStatus } = useTicketRelationships(
    record, canOpenGraph && !history && !progression, revision,
  )
  const inboxPass = useMemo(() => readAskInboxPass(new URLSearchParams(detailContext)), [detailContext])
  const waitForQuestion = inboxPass?.at && (attentionRequest || decisionRequest)
    && (session.pending || (actorKind === 'human' && !task))
  const activity = useLoadedPages(history || showGraph || waitForQuestion ? null : `/tasks/${id}/activity`,
    progression ? { view: 'progression' } : {}, inboxPass?.at ? questionRevision : revision, activityPageOptions)
  const canWatch = signedIn && task && !history && !knowledge && !showProgression
  const canAnswer = task && mayAnswer(task, session)
  const human = session.data?.actor?.kind === 'human'
  const portalTeam = actorKind === 'portal' && session.data?.capabilities?.team_asks === true
  const requestId = (signedIn || portalTeam) && decisionRequest === undefined ? attentionRequest : undefined
  const decisionPass = decisionRequest ? inboxPass : undefined
  const attention = useAttentionRequestsPage({
    taskId: id, requestId, readRequests: human && !history && !progression && !knowledge,
    viewer: session.data?.actor,
  }, questionRevision)
  const loadingAttention = decisionRequest === undefined && ((session.pending && !session.data)
    || (attention.pending && !attention.data && !attention.error))
  const decisionsReturnHref = decisionPass ? askInboxReturnHref(decisionProject, decisionPass) : decisionsHref(decisionProject)
  const returnToDecisions = <BackLink className="decision-return" href={decisionsReturnHref}>Return to Inbox</BackLink>
  const decisionReceipt = <InboxReceiptActions project={decisionProject} revision={revision} showReturn={false} actionBar={{}}
    pass={decisionPass} after={decisionPass && { kind: 'decision', id: decisionRequest }} showAskCount />
  const viewerId = session.data?.actor?.id
  const currentQuestion = signedIn ? record?.ticket_question : null
  const linkedQuestion = currentQuestion && String(currentQuestion.request_id) === decisionRequest ? currentQuestion : null
  const startedHere = Boolean(viewerId && decisionStarted?.viewer === viewerId && decisionStarted.request === decisionRequest)
  const sharedLink = Boolean((linkedQuestion && !linkedQuestion.assigned_to_viewer) || (startedHere && decisionRequest !== undefined))
  const ticketQuestion = decisionRequest === undefined ? currentQuestion : linkedQuestion
  const showTicketQuestion = state === 'human_review' && (decisionRequest === undefined || linkedQuestion)
  const resolvedQuestion = signedIn && !ticketQuestion && !startedHere && activity.data?.items.find(event =>
    event.action === 'decide' && event.context?.routed_to && (decisionRequest === undefined
      ? event.id === task?.event_id : String(event.context.request_event_id) === decisionRequest))
  const resolvedQuestionReceipt = resolvedQuestion && <DecisionAnswerReceipt
    receipt={{}} requestId={resolvedQuestion.context.request_event_id} revision={revision} resolverProfile={resolvedQuestion.actor_profile}
    originalQuestion={activity.data.items.find(event => event.id === resolvedQuestion.context.request_event_id)}
    fallback={{
      event_id: resolvedQuestion.id, note: resolvedQuestion.note, choice: resolvedQuestion.context.choice,
      selected_choices: resolvedQuestion.context.selected_choices,
      details: resolvedQuestion.details, resolved_by: resolvedQuestion.actor,
    }} />
  const ticketDecision = (showTicketQuestion || startedHere) && <>
    {showTicketQuestion && <>
      {!ticketQuestion && <TaskWaitAge task={task} />}
      {!ticketQuestion && (task.waiting_on || task.blockers) && <p><Dependency task={task} /></p>}
      <QuestionPrompt task={task} question={ticketQuestion}>
        {!canAnswer && !ticketQuestion && <Options options={task.context?.choices} />}
      </QuestionPrompt>
    </>}
    <DecisionForm key={session.data?.actor?.id ?? session.data?.actor?.name ?? ''}
      task={task} session={session} project={decisionProject} revision={revision}
      onChanged={onChanged} onAnswerStarted={() => setDecisionStarted({ viewer: viewerId, request: decisionRequest })}
      receiptAction={decisionReceipt} ticketQuestion={ticketQuestion} linkedRequestId={decisionRequest} inboxPass={decisionPass}
      showNext={canAnswer} />
  </>
  const personalReceipt = human && resolvedQuestion && [resolvedQuestion.actor, resolvedQuestion.context.routed_to].includes(viewerId)
  const directQuestion = decisionRequest !== undefined
  const questionBody = task?.demoExample ? <>
    <QuestionPrompt task={task}><Options options={task.context.choices} /></QuestionPrompt>
    <a href="../#decision">Read-only demo · Try an answer on the homepage →</a>
  </> : !directQuestion ? ticketDecision || resolvedQuestionReceipt
    : decisionRequest === null ? <p role="status">This decision request is unavailable.</p>
      : sharedLink ? ticketDecision
        : resolvedQuestionReceipt && !personalReceipt ? resolvedQuestionReceipt
        : <LinkedDecision key={`${id}:${decisionRequest}:${viewerId || ''}`}
          ticket={id} requestId={decisionRequest} task={task} session={session} project={decisionProject} revision={revision}
          onChanged={onChanged} receiptAction={decisionReceipt} ticketQuestion={linkedQuestion} inboxPass={decisionPass} />
  const showQuestionReturn = directQuestion ? !sharedLink : (showTicketQuestion && canAnswer) || startedHere
  const scopeProject = detailProject || taskProject
  const queueHref = returnHref || (allProjects ? '#scope=all'
    : scopeProject === 'T' && preferredProject === 'T' ? '#board' : `#project=${scopeProject}`)
  const fromDecision = (history || showProgression) && decisionRequest !== undefined
  const backHref = fromSearch ? searchHref(fromSearch)
    : fromDecision ? decisionsReturnHref : knowledge ? entryHref(task.key) : queueHref
  const backLabel = fromSearch ? 'Back to Search results'
    : fromDecision ? 'Return to Inbox' : knowledge ? 'Open in Brain' : 'Back to Tasks'
  const properties = task && !knowledge ? ticketProperties(record, state) : []
  const detailed = Boolean(record && !knowledge && (record.brief || record.checklist.length || record.sources.length
    || record.related_tasks?.length || record.goal?.tickets.length || state === 'human_review' || properties.length
    || record.ticket_fields?.fields?.length || record.rollout?.current))
  const showContext = detailed || showProgression
  const sidebar = wide && showContext
  const anchor = taskHref(id)
  const context = fromSearch ? ticketSearchParams(fromSearch) : new URLSearchParams()
  if (decisionProject) context.set('decision-scope', decisionProject)
  if (decisionRequest !== undefined) context.set('decision-request', decisionRequest ?? '')
  if (attentionRequest) context.set('attention-request', attentionRequest)
  const currentHref = knowledge ? (context.size ? `${anchor}?${context}` : anchor)
    : ticketDetailHref(task?.key || id, detailContext ?? context, allProjects ? undefined : scopeProject)
  const graphHref = canOpenGraph ? recordGraphHref(currentHref) : undefined
  const ticketContext = task && !knowledge && <TicketContext key={JSON.stringify([id, viewerId])} record={record} task={task} state={state}
    wide={sidebar} detailed={showContext} properties={properties} showRelated={Boolean(showProgression)} />
  const heading = <>
      {!knowledge && (task || showPendingTicketNavigation(detail)) && (
        <TicketDetailNavigation ticket={task?.key || id} currentHref={currentHref} hasGoal={task ? Boolean(record.goal_ticket) : undefined}
          current={history ? 'history' : progression ? 'progression' : 'ticket'} />
      )}
      <TicketDetailHeading ticket={taskLabel(id, task?.key)} titleId={`task-heading-${id}`} title={knowledge ? undefined : task?.title}
        goalLabel={!knowledge && record?.goal ? (record.goal.kind === 'standing' ? 'Standing goal' : 'Milestone') : undefined}
        kind={knowledge ? 'Brain' : undefined}
        backLink={knowledge && !fromSearch && !fromDecision
          ? <NavigationLink className="back-link" href={backHref}><NavigationLabel>{backLabel}</NavigationLabel></NavigationLink>
          : <BackLink className="back-link" href={backHref}>{backLabel}</BackLink>}
        actions={!showGraph && <>
          {knowledge && <BoardLink className="history-link" href={historyHref(currentHref)}>History</BoardLink>}
          <TicketHeadingActions key={session.data?.actor?.id} watchId={canWatch ? id : undefined}
            watchReference={taskLabel(id, task?.key)} revision={revision} onChanged={onChanged} />
        </>}>
        <MarkdownInline text={task?.title || `Task ${taskLabel(id)}`} relatedTasks={inlineRelatedTasks} />
      </TicketDetailHeading>
  </>
  if (showGraph) {
    return <article ref={article} id={anchor.slice(1)} className="record-detail-frame task-detail"
      aria-labelledby={`task-heading-${id}`} tabIndex={-1}>
      {heading}
      <RecordGraph focal={{ ...task, url: currentHref }} relationships={relationships} ready={relationshipsReady}>
        {relationshipStatus}
      </RecordGraph>
    </article>
  }
  if (history && task) {
    return (
      <article ref={article} id={anchor.slice(1)} className="record-detail-frame task-detail" aria-label="History" tabIndex={-1}>
        {!knowledge && heading}
        <RecordHistory record={taskLabel(id, task.key)} currentHref={currentHref} history={history} revision={revision}
          knowledge={knowledge} />
      </article>
    )
  }
  const content = (
    <article ref={article} id={anchor.slice(1)} className={`record-detail-frame task-detail${knowledge ? '' : ' record-detail-typography'}${sidebar ? ' has-sidebar' : ''}`}
      aria-labelledby={`task-heading-${id}`} tabIndex={-1}>
      {heading}
      {task && !knowledge && !showProgression && <TicketEventSource sources={record.sources} />}
      {task && !knowledge && !sidebar && <div className="ticket-primary-identity">
        <TicketIdentity task={task} state={state} goalHealth={record.goal_health} />
      </div>}
      <ResourceStatus resource={detail} label="task details" />
      {showProgression ? <TicketProgression id={id} record={record} activity={activity} context={ticketContext} /> : knowledge ? (
        <div className="knowledge-record-content">
          {record.brief && <Markdown text={record.brief} className="prose detail-brief" relatedTasks={inlineRelatedTasks} />}
          {Boolean(record.sources?.length || record.related_tasks?.length) &&
            <div className="ticket-context-content"><TicketReferences record={record} /></div>}
          <StagedWork changes={record.knowledge_stages?.filter(change => change.entry === task.key)}
            canReview={sharedRead && !preview} revision={revision} />
          {sharedRead && <TicketKnowledgeLinks ticket={task.key} revision={revision} />}
          <RecordActivity id={id} task={task} activity={activity} knowledge />
        </div>
      ) : loadingAttention ? <ResourceStatus resource={{ pending: true }} label="ticket content" /> : <div className="ticket-detail-layout">
        <div className="ticket-detail-work">
          {task && state !== 'human_review' && <section className={`ticket-focus ${state}`} aria-label={summary} id="ticket-outcome">
            {state === 'waiting' ? <div className="ticket-wait-condition">
              <div className="ticket-focus-heading">
                <h2>{summary}</h2>
                <TaskWaitAge task={task} />
              </div>
              {dependency}
              <EvidenceLinks links={task.links} />
            </div> : <>
              <h2>{summary}</h2>
              <TaskWaitAge task={task} />
              {dependency}
            </>}
            {task.peer_request && <PeerRequestContext task={task} />}
            {returned ? <>
              <div>Peer result acknowledged{returned.reference && <> in <TaskLink reference={returned.reference} /></>}.</div>
              {task.dri && <div><Assignee task={task} compact /> will decide the next step.</div>}
            </> : <Markdown text={task.note} relatedTasks={inlineRelatedTasks} />}
            {!preview && actorKind === 'agent' && viewerId === task.dri && state === 'in_progress'
              && record.stalled_pause !== undefined &&
              <StillWorking key={JSON.stringify([viewerId, task.event_id, record.stalled_pause])}
                ticket={task.key} event={task.event_id} pause={record.stalled_pause} onChanged={onChanged} />}
            {record.goal?.parked_note && <>
              <h3>Owner’s note</h3>
              <Markdown text={record.goal.parked_note} relatedTasks={inlineRelatedTasks} />
            </>}
            {record.goal?.resume_review_time && (
              <p>Resume at the next {record.goal.resume_review_time} {record.goal.resume_review_time_zone || 'Pacific'} goal review.</p>
            )}
            {record.routine_explore_paused && state !== 'done' && state !== 'closed' &&
              <p className="section-message">Routine Explore is paused.</p>}
            {record.goal_review_prompt && <>
              <h3>Goal review</h3>
              <Markdown text={record.goal_review_prompt.prompt} />
            </>}
            <WorkflowPrompt entry={record.workflow_prompt} />
            <ClosureReference context={task.context} />
            {!canAnswer && <Options options={task.context?.choices} />}
            {state !== 'waiting' && <EvidenceLinks links={task.links} />}
          </section>}
          {questionBody && <section className="ticket-focus ticket-attention" id="ticket-question" aria-label="Question"
            tabIndex={-1}>
            <div className="ticket-focus-heading"><h2>Question</h2>{signedIn && showQuestionReturn && returnToDecisions}</div>
            {questionBody}
          </section>}
          {signedIn && !preview && record?.fyi_suggestions?.filter(entry => entry.owner === viewerId).map(entry =>
            <section key={entry.request_id} className="ticket-focus">
              <h2>Private FYI suggestion</h2>
              <p className="event-meta">FYI {entry.request_id} · Revision {entry.revision} · {profileName(entry.author, entry.author_profile)} · <ReportTime at={entry.at} /></p>
              <p className="fyi-comment">{entry.text}</p>
            </section>)}
          {task && !preview && <RecordFeedback key={`feedback:${id}:${viewerId || ''}`} recordKey={task.key || id}
            feedback={record.feedback} signedIn={signedIn} onChanged={onChanged} />}
          {task && (human || record.ticket_asks?.length || (portalTeam && requestId)) && <AttentionRequestRows
            key={`attention:${session.data?.actor?.id || ''}:${id}:${requestId || 'all'}`}
            taskId={id} requestId={requestId} project={decisionProject} revision={revision}
            inboxPass={signedIn && requestId ? inboxPass : undefined}
            onChanged={onChanged} page={attention}
            ticketAsks={record?.ticket_asks} viewer={session.data?.actor} />}
          {task && <>
            {signedIn && <SentAttentionRequests key={`sent:${id}:${session.data.actor.id}`}
              ticket={task.key || id} revision={revision} />}
            {record.goal?.tickets.length > 0 && (
              <section className="ticket-goal-work" aria-labelledby={`goal-work-${id}`}>
                <h2 id={`goal-work-${id}`}>Linked work for this goal</h2>
                <ul className="context-list">
                  {record.goal.tickets.map(ticket => <li key={ticket.id}>
                    <TaskLink id={ticket.id} reference={ticket.key} title={ticket.title} /> <LastReported task={ticket} />
                  </li>)}
                </ul>
              </section>
            )}
            {record.brief && <section className="detail-brief" aria-labelledby={`task-description-${id}`}>
              <h2 id={`task-description-${id}`}>Description</h2>
              <Markdown text={record.brief} className="prose" relatedTasks={inlineRelatedTasks} />
            </section>}
            {record.checklist.length > 0 && (
              <details className="detail-checklist" open={checklistOpen}
                onToggle={event => setChecklistOpen(event.currentTarget.open)}>
                <summary>
                  <span>Checklist</span>
                  <span>{checklistProgressText(task)}</span>
                </summary>
                <ChecklistSteps steps={record.checklist} relatedTasks={inlineRelatedTasks} showMissingTimes />
              </details>
            )}
            <DetailRelationships key={id} groupTickets initialLimit={30} relationships={relationships}
              graphHref={graphHref} ready={relationshipsReady}>
              {relationshipStatus}
            </DetailRelationships>
            {signedIn && !preview && session.data.attachments_enabled !== false && (
              <TicketAttachments key={`${session.data.actor.id}:${task.key || id}`}
                ticket={task.key || id} revision={revision} readOnly onChanged={onChanged} />
            )}
            <TicketRecurrence schedule={record.recurrence} />
          </>}
        </div>
        {ticketContext}
        {task && (
          <div className="ticket-detail-history">
            {record.workers.length > 0 && (
              <section className="detail-workers" aria-label="Recorded worker runs">
                <h2>Recorded worker runs</h2>
                <ul className="worker-run-list" role="list">
                  {record.workers.map(worker => (
                    <li key={worker.id}>
                      <details className="worker-run-details">
                        <summary>
                          W-{worker.id} · {profileName(worker.worker, worker.worker_profile)} · <WorkerRunState run={worker} showResult={false} />
                          <WorkerRunSummaryTime run={worker} />
                        </summary>
                        <WorkerRunTiming run={worker} showSeconds />
                        <section>
                          <h3>Assignment</h3>
                          <WorkerAssignment run={worker} empty={<p className="section-message">No assignment recorded.</p>} />
                        </section>
                        <section>
                          <h3>Result</h3>
                          <WorkerResult result={worker.result} />
                          {worker.report && <Markdown text={worker.report} />}
                          {worker.disposition && <Markdown text={worker.disposition} />}
                          {!worker.result && !worker.report && !worker.disposition &&
                            <p className="section-message">No result recorded.</p>}
                        </section>
                      </details>
                    </li>
                  ))}
                </ul>
              </section>
            )}
            <RecordActivity id={id} task={task} activity={activity}>
              {!record.recurrence && activity.data?.recurrence_runs == null && <RecurringRuns key={id} history={record.recurring_runs} />}
            </RecordActivity>
          </div>
        )}
      </div>}
    </article>
  )
  if (!human || !inboxPass?.at || !(requestId || decisionRequest)) return content
  const after = requestId ? { kind: 'request', id: requestId } : { kind: 'decision', id: decisionRequest }
  return <QuestionInboxReads key={viewerId} project={decisionProject} revision={questionRevision} pass={inboxPass} after={after}>
    {content}
  </QuestionInboxReads>
}

export function ActivityEntry({ event, selected = false, project }) {
  const { formatTimestamp } = useTimeZone()
  const actor = profileName(event.actor, event.actor_profile)
  const result = activityHeadline(event)
  const scheduledReturn = isScheduledReturn(event)
  const label = isDecisionActivity(event) ? actions.decision : isCheckpointActivity(event) ? actions.checkpoint : event.label
  const href = projectHref(eventHref(event.id), project)
  return (
    <li className="event-row activity-entry" id={eventHref(event.id).slice(1)}
      tabIndex={-1} aria-current={selected ? 'location' : undefined}>
      <ActivityMark event={event} />
      <div className="activity-entry-content">
        {(result || event.context?.choice) && <p className="activity-result event-summary">
          {event.context?.choice && <strong><MarkdownInline text={event.context.choice} />{result && ' · '}</strong>}
          <MarkdownInline text={result} relatedTasks={event.related_tasks} />
        </p>}
        <div className="activity-entry-line event-meta">
          <TaskLink reference={event.task_key} id={event.task_id} title={event.task_title} />
          <span>{actor}</span>
          {selected && <BoardLink href={href}>Linked event</BoardLink>}
          <ActivityWait event={event} headline={result} />
          {label && <span>{label}</span>}
          {selected ? <ReportTime at={event.at} /> : (
            <BoardLink href={href} aria-label={`Open activity by ${actor} at ${formatTimestamp(event.at)}`}>
              <ReportTime at={event.at} linked />
            </BoardLink>
          )}
        </div>
        <ActivityChanges event={event} />
        {!scheduledReturn && <EvidenceLinks links={event.links} />}
        <OutcomeNote event={event} headline={result} disclosure="event-disclosure"
          disclosureLabel={scheduledReturn ? 'Previous handoff' : 'Details'} disclosureOpen={selected}
          withEvidence={scheduledReturn} choiceShown waitShown={event.action === 'wait'} />
      </div>
    </li>
  )
}

export function WorkLog({ requested, revision, ownerProfiles, fragment = 'activity', project, onFiltersChange }) {
  const { formatDay } = useTimeZone()
  const login = useSignInHref(`#${fragment}`)
  const params = new URLSearchParams(fragment.split('?', 2)[1])
  const actor = params.get('actor')?.trim().slice(0, 160) || ''
  const group = actor ? '' : params.get('dri_group') || ''
  const lines = useReportingLines(project, revision)
  const requestedAction = params.get('action')
  const wakes = requestedAction === 'wake'
  const wakeMode = wakes ? params.get('wake_status') : null
  const pendingWakes = wakeMode === 'pending'
  const goalWakes = wakeMode === 'goals'
  const allWakes = wakeMode === 'all'
  const action = wakes || Object.hasOwn(actions, requestedAction) ? requestedAction : ''
  const significant = !wakes && params.get('detail') === 'outcomes'
  const hideRequests = params.get('hide_requests') === 'true'
  const [actorDraft, setActorDraft] = useState(null)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const filterToggle = useRef(null)
  const actorInput = useRef(null)
  const filterCount = [actor || group, action, significant, hideRequests].filter(Boolean).length
  const filtered = filterCount > 0
  const countRemaining = !wakes && !requested
  const page = useLoadedPages('/activity', { ...projectFilters(project), ...(group ? { dri_group: group } : { actor }), action, detail: significant ? 'outcomes' : 'all',
    ...(!wakes && { omit_deleted: true }),
    ...(hideRequests && { hide_requests: true }), ...(wakeMode && { wake_status: wakeMode }),
    ...(countRemaining && { remaining_count: true }) }, revision, wakes ? undefined : activityPageOptions)
  const items = page.data?.items || []
  const linked = useResource(requested ? `/activity/${requested}` : null, revision)
  const linkedEvent = linked.data?.event || linked.data
  useContentTitle(linkedEvent && linkedEvent.action !== 'deleted' ? activityHeadline(linkedEvent) || linkedEvent.label : null)
  const showLinkedErrorAnchor = linked.error && !linkedEvent && !isBackendError(linked.error)
  const days = new Map()
  for (const event of items) {
    if (!wakes && event.id === requested) continue
    const day = formatDay(wakes ? event.source_at : event.at)
    if (!days.has(day)) days.set(day, [])
    days.get(day).push(event)
  }
  const selection = group ? 'group:' + group : actor
  const actorNames = new Map()
  for (const [id, name] of groupChoices(lines.data?.items, selection)) addFilterName(actorNames, id, { name })
  for (const [key, profile] of Object.entries(ownerProfiles || {})) addFilterName(actorNames, key, profile)
  if (!wakes) for (const event of items) addFilterName(actorNames, event.actor, event.actor_profile)
  if (linkedEvent) addFilterName(actorNames, linkedEvent.actor, linkedEvent.actor_profile)
  const actorLabel = !group && actorDraft?.actor === actor ? actorDraft.label
    : ([...actorNames].find(([, key]) => key === selection)?.[0] || profileName(actor))

  function changeFilters(next, replace = false) {
    const filters = { actor, group, action, significant, hideRequests, wakeMode, ...next }
    const scope = new URLSearchParams({
      ...(params.has('project') || params.get('scope') === 'all' ? projectFilters(project) : {}),
      ...(filters.actor && { actor: filters.actor }),
      ...(filters.group && { dri_group: filters.group }),
      ...(filters.action && { action: filters.action }),
      ...(filters.action === 'wake' && filters.wakeMode && { wake_status: filters.wakeMode }),
      ...(filters.action !== 'wake' && filters.significant && { detail: 'outcomes' }),
      ...(filters.hideRequests && { hide_requests: 'true' }),
    })
    const base = requested ? eventHref(requested).slice(1) : 'activity'
    onFiltersChange(scope.size ? `${base}?${scope}` : base, replace)
  }

  function clearFilters() {
    setActorDraft(null)
    changeFilters({ actor: '', group: '', action: '', significant: false, hideRequests: false })
    const target = filterToggle.current?.getClientRects().length ? filterToggle.current : actorInput.current
    target?.focus()
  }
  return (
    <section className="work-log" id="work-log-title" aria-labelledby="activity" tabIndex={-1}>
      <div className="page-heading activity-heading">
        <h1 id="activity">{pendingWakes ? 'Pending notification diagnostics' : goalWakes ? 'Goal wake receipts' : allWakes ? 'Wake diagnostics' : 'Activity'}</h1>
        <div className="activity-filter-controls">
          <button type="button" className="activity-filter-toggle" ref={filterToggle}
            aria-expanded={filtersOpen} aria-controls="activity-filters" data-active={filtered}
            onClick={() => setFiltersOpen(open => !open)}>
            {filtered ? `Filters (${filterCount})` : 'Filters'}
          </button>
          {filtered && <button type="button" className="activity-filter-clear" onClick={clearFilters}>Clear filters</button>}
        </div>
      </div>
      {hideRequests && <HiddenPeerRequests onClear={() => changeFilters({ hideRequests: false })} />}
      <div className={`filters log-filters${wakes ? '' : ' event-filters'}`} id="activity-filters" data-open={filtersOpen}>
        <label>
          {wakes ? 'Agent' : 'Actor'}
          <input type="text" list="activity-actors" ref={actorInput} maxLength={160} value={actorLabel} onChange={event => {
            const label = event.target.value
            const selected = actorNames.get(label)
            const group = groupValue(selected)
            const actor = group ? '' : selected || label.trim()
            setActorDraft(group ? null : { actor, label })
            changeFilters({ actor, group }, true)
          }} />
          <datalist id="activity-actors">
            {[...actorNames.keys()].sort().map(name => <option key={name} value={name} />)}
          </datalist>
        </label>
        <label>
          Action
          <select value={action} onChange={event => changeFilters({ action: event.target.value, wakeMode: 'all' })}>
            <option value="">All actions</option>
            <option value="wake">Wake</option>
            {Object.entries(actions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        {!wakes && <label>
          Events
          <select value={significant ? 'outcomes' : 'all'} onChange={event => changeFilters({ significant: event.target.value === 'outcomes' })}>
            <option value="all">All events</option>
            <option value="outcomes">Significant events</option>
          </select>
        </label>}
      </div>
      {lines.error && <ResourceStatus resource={lines} label="reporting lines" />}
      {wakes && <>
        <label>Wake records
          <select value={pendingWakes || goalWakes || allWakes ? wakeMode : ''}
            onChange={event => changeFilters({ wakeMode: event.target.value })}>
            <option value="all">All diagnostics</option>
            <option value="">Ready wake activity</option>
            <option value="pending">Pending notification diagnostics</option>
            <option value="goals">Goal wake receipts</option>
          </select>
        </label>
        <p>{pendingWakes ? 'Current Ready work and the wake evidence recorded so far.'
          : allWakes ? 'Ready events, dispatch attempts, and signed pickup evidence.'
          : goalWakes ? 'App acceptance and signed goal completion are recorded separately. App delivery is unconfirmed here.'
            : 'Ready events can trigger a wake. The log shows the delivery method and steps when Taskboard has evidence.'}</p>
        <BoardLink href={pendingWakes ? agentDeliveryHref(project, actor) : deliveryHistoryHref(project || 'all', actor)}>
          {pendingWakes ? 'Inbox preview' : 'App delivery history'}
        </BoardLink>
      </>}
      {showLinkedErrorAnchor
        ? <div id={eventHref(requested).slice(1)} tabIndex={-1}>
          <ResourceStatus resource={linked} label="linked activity" />
        </div>
        : <ResourceStatus resource={linked} label="linked activity" />}
      {linkedEvent && (
        <section className="outcome-day" aria-labelledby="linked-activity-heading" key={linkedEvent.id}>
          <h2 id="linked-activity-heading">Linked event</h2>
          {linkedEvent.action === 'deleted'
            ? <BoardLink href={historyHref(taskHref(linkedEvent.task_id, linkedEvent.task_key), linkedEvent.id)}>
              Open ticket history
            </BoardLink>
            : <ol className="event-list" role="list">
              <ActivityEntry event={linkedEvent} selected project={project} />
            </ol>}
        </section>
      )}
      {wakes && page.error?.status === 401
        ? <p className="section-message"><a href={login}>Sign in with Raft to view {
          pendingWakes ? 'pending notification diagnostics' : goalWakes ? 'goal wake receipts' : 'wake diagnostics'
        }</a></p>
        : <ResourceStatus resource={page} label="activity" />}
      {page.data?.items.length === 0 && !linked.pending && !linkedEvent && (
        <p className="section-message" role="status">{pendingWakes ? 'No pending notifications for these filters.'
          : goalWakes ? 'No goal wake receipts for these filters.'
          : allWakes ? 'No wake records for these filters.'
          : filtered ? 'No matching activity.' : 'No activity to show.'}</p>
      )}
      {[...days].sort(([left], [right]) => right.localeCompare(left)).map(([day, events]) => (
        <section className="outcome-day" aria-label={day} key={day}>
          <h2><ActivityDate day={day} /></h2>
          <ol className="event-list" role="list">
            {events.map(event => wakes ? <NotificationLogEntry key={event.id} item={event} />
              : <ActivityEntry key={event.id} event={event} project={project} />)}
          </ol>
        </section>
      ))}
      <LoadMore page={page} label="activity" remainingCount={countRemaining ? page.data?.remaining_count : undefined} />
    </section>
  )
}
