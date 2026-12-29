import React, { useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { Reply } from 'lucide-react'
import { useResource } from './data.js'
import { Assignee, ChecklistSteps, ClosureReference, Dependency, EvidenceLinks, PeerRequestContext, ReminderWhen, LastReported, ResourceStatus, Status, TaskLink, checklistProgressText, eventHref, profileName, taskHref, taskLabel, taskState } from './shared.jsx'
import { ReportTime } from './ReportTime.jsx'
import { reportTaskCue } from './workCopy.js'
import { Markdown, MarkdownExcerpt, MarkdownInline } from './Markdown.jsx'
import { TaskWaitAge } from './WaitAge.jsx'
import InlineMedia from './InlineMedia.jsx'
import PriorityCue from './PriorityCue.jsx'

export function ChecklistProgress({ task }) {
  const total = task.checklist_total
  const resolved = task.checklist_resolved ?? task.checklist_completed
  if (!total) return null
  const scanning = resolved > 0 && resolved < total
  return (
    <span className="task-progress">
      <span className="task-progress-bar">
        <progress value={resolved} max={total} aria-label={`Checklist for ${taskLabel(task.id, task.key)}`}
          aria-valuetext={checklistProgressText(task)} />
        {scanning && <span className="task-progress-glow" aria-hidden="true"
          style={{ width: `${resolved / total * 100}%` }} />}
      </span>
      <span aria-hidden="true">{resolved}/{total}{resolved !== task.checklist_completed && ' resolved'}</span>
    </span>
  )
}

function RowChecklist({ task, revision }) {
  const resource = useResource(`/tasks/${task.key || task.id}`, revision)
  return (
    <>
      <ResourceStatus resource={resource} label="checklist" />
      {resource.data && <ChecklistSteps steps={resource.data.checklist} />}
    </>
  )
}

const releaseLabels = {
  released: 'Released',
  fix_forward: 'Needs repair',
  rolled_back: 'Rolled back',
  rejected: 'Release rejected',
  rollback_failed: 'Rollback failed',
}

function ReportReleaseResult({ receipt }) {
  const label = receipt.status === 'released' && receipt.release_number != null
    ? `Released in #${receipt.release_number}`
    : releaseLabels[receipt.status]
  if (!label) return null
  return (
    <p className="event-meta">
      <strong>{label}</strong>
      <ReportTime at={receipt.at} />
      {receipt.receipt_url && <BoardLink href={receipt.receipt_url}>Release receipt</BoardLink>}
    </p>
  )
}

function ReportPeerRequester({ ask }) {
  const requester = profileName(ask.requester, { name: ask.requester_name })
  return (
    <p className="report-peer-request">
      <InlineMedia><Reply size={14} aria-hidden="true" focusable="false" /></InlineMedia>
      Responding to {requester}’s request
      {ask.phase === 'asked' && ask.asked_at && <> <ReportTime at={ask.asked_at} /></>}
    </p>
  )
}

export function TaskRow({ task, owner = true, selected = false, report = false, ownReport = false, revision,
  compactQueue = false, searchQuery, publicPreview = false, projectLabel, hideUnknownProgress = false, showStatus = true, profileReady = false, actions, detailHref }) {
  const [showChecklist, setShowChecklist] = useState(false)
  const checklistId = `row-checklist-${task.id}`
  const reportSummary = report === 'summary'
  const detailedReport = report && !reportSummary && !publicPreview
  const state = taskState(task)
  const ask = publicPreview ? undefined : task.peer_request
  const showRequester = reportSummary && ['asked', 'in_progress'].includes(ask?.phase)
  const parkedRequest = showRequester && state === 'parked'
  const cue = report ? reportTaskCue(task, parkedRequest) : null
  const needsDecision = reportSummary && !publicPreview && task.summary_needs_decision
  const currentWork = report && (state === 'in_progress' || state === 'waiting' || needsDecision)
  const showLeadingStatus = showStatus && (reportSummary || currentWork)
  const dependency = task.wait_trigger || task.waiting_on || task.blockers
  const activityAt = task.last_activity_at || task.at
  const showReportedProgress = !publicPreview && (!hideUnknownProgress || (task.reported_progress?.id && task.reported_progress.at)) && (state === 'in_progress'
    || (reportSummary && task.reported_progress !== undefined))
  const progressReport = task.reported_progress
  const detailNote = detailedReport && (cue ? cue.details : task.note)
  const fullNextStep = profileReady && cue?.text
  const showDetails = detailedReport && (fullNextStep || detailNote || task.links?.length > 0 || task.event_id)
  const detailsLabel = fullNextStep ? 'Next step and evidence' : 'Update and evidence'
  const cueLabel = publicPreview ? task.summary_label : detailedReport && !profileReady && cue?.label
  const step = cue?.text && (
    <div className="report-task-cue">
      {cueLabel && <strong>{cueLabel}</strong>}
      {reportSummary || profileReady ? <MarkdownExcerpt text={cue.text} className="task-row-note summary-next-step" />
        : <Markdown text={cue.text} className="task-row-note prose" links={!publicPreview} />}
      {detailedReport && task.release_result && task.at && <p className="event-meta">Step updated <ReportTime at={task.at} /></p>}
    </div>
  )
  const lastActivity = detailedReport && activityAt && !showReportedProgress &&
    <span>Last activity <ReportTime at={activityAt} label={profileReady ? 'Last activity' : undefined} /></span>
  const reportTime = showReportedProgress && (state === 'in_progress' ? <LastReported task={task} showWatcher /> :
    <p className="event-meta">
      {progressReport
        ? <>Progress last reported <BoardLink href={eventHref(progressReport.id)}><ReportTime at={progressReport.at} linked /></BoardLink></>
        : 'Progress report time unknown'}
    </p>
  )
  const context = (
    <>
      {currentWork && step}
      {!reportSummary && !publicPreview && <PeerRequestContext task={task} workflowStatusShown={showStatus || profileReady} />}
      {currentWork && lastActivity && <p className="event-meta">{lastActivity}</p>}
      {currentWork && !reportSummary && <TaskWaitAge task={task} />}
      {reportTime}
      {dependency && (
        <p className="task-dependency"><Dependency task={task} publicPreview={publicPreview} /></p>
      )}
      {needsDecision && <p className="task-dependency">Waiting on <strong>you</strong></p>}
      {!currentWork && step}
      {detailedReport && task.release_result && <ReportReleaseResult receipt={task.release_result} />}
      {detailedReport && cue?.text && ownReport && task.release_after_step && (
        <p className="report-note">Review your next step after this release result.</p>
      )}
      {!report && task.note && (state === 'human_review'
        ? <Markdown text={task.note} className="task-decision-note prose" />
        : <p className="task-row-note"><MarkdownInline text={task.note} /></p>)}
      {!publicPreview && <>
        <ClosureReference context={task.context} />
        <ReminderWhen context={task.context} className="task-dependency" />
      </>}
      {showDetails && (
        <details className="report-details" open={report === 'agent' && !fullNextStep}>
          <summary aria-label={`${detailsLabel} for ${taskLabel(task.id, task.key)}`}>{detailsLabel}</summary>
          {fullNextStep && <Markdown text={fullNextStep} />}
          {detailNote && <Markdown text={detailNote} />}
          <EvidenceLinks links={task.links} />
          {task.event_id && <BoardLink href={eventHref(task.event_id)}>Open activity entry</BoardLink>}
        </details>
      )}
      {!report && <EvidenceLinks links={task.links} />}
      {showRequester && <ReportPeerRequester ask={ask} />}
      {reportSummary && !publicPreview && <PeerRequestContext task={task} showState={false} />}
    </>
  )
  return (
    <li className={`task-row${selected ? ' selected' : ''}${report ? ' report-task' : ''}${reportSummary ? ' report-task-summary' : ''}${currentWork ? ' report-current-work' : ''}${profileReady ? ' profile-ready-row' : ''}`}
      data-report-row={report ? `task:${task.key || task.id}` : undefined}>
      {showLeadingStatus && <div className="report-work-status"><Status state={state} stage={task.stage} /></div>}
      <div className="task-row-heading">
        <TaskLink reference={task.key} id={task.id} title={task.title} current={selected} searchQuery={searchQuery}
          detailHref={detailHref} publicHref={publicPreview ? task.public_url || null : undefined} />
        <PriorityCue priority={task.priority} />
        <div className="task-row-meta">
          {projectLabel && <span className="report-project-label">{projectLabel}</span>}
          {compactQueue && <span className="queue-task-key ticket-id" aria-hidden="true">{taskLabel(task.id, task.key)}</span>}
          {!showLeadingStatus && <Status state={state} stage={task.stage} stageOnly={!showStatus || profileReady} />}
          {!reportSummary && !currentWork && <TaskWaitAge task={task} />}
          {owner && <Assignee task={task} compact />}
          {compactQueue && task.last_activity_at && <span className="last-activity">
            Last activity <ReportTime at={task.last_activity_at} />
          </span>}
          {!currentWork && lastActivity}
          {task.completed_at && <span>Completed <ReportTime at={task.completed_at} /></span>}
        </div>
        {actions}
      </div>
      <div className="task-row-context">{context}</div>
      {reportSummary && !publicPreview && task.checklist_total > 0 ? (
        <BoardLink className="task-checklist" href={taskHref(task.id, task.key)}
          aria-label={`Checklist for ${taskLabel(task.id, task.key)}, ${checklistProgressText(task)}`}>
          <ChecklistProgress task={task} />
        </BoardLink>
      ) : detailedReport && task.checklist_total > 0 ? (
        <>
          <button type="button" className="task-checklist" aria-expanded={showChecklist} aria-controls={checklistId}
            aria-label={`Checklist for ${taskLabel(task.id, task.key)}, ${checklistProgressText(task)}`}
            onClick={() => setShowChecklist(open => !open)}>
            <ChecklistProgress task={task} />
          </button>
          <div className="task-checklist-steps" id={checklistId} hidden={!showChecklist}>
            {showChecklist && <RowChecklist task={task} revision={revision} />}
          </div>
        </>
      ) : <ChecklistProgress task={task} />}
    </li>
  )
}

export function TaskRows({ items, owner = true, selected, label, report, ownReport, revision, compactQueue = false,
  listRef, onClickCapture, searchQuery, publicPreview = false, projectNames, showStatus = true, profileReady = false, rowActions, rowHref }) {
  if (!items?.length) return null
  return (
    <ol ref={listRef} onClickCapture={onClickCapture} className={compactQueue ? 'task-rows compact-queue-rows' : 'task-rows'}
      aria-label={label} role="list">
      {items.map(task => (
        <TaskRow key={task.id} task={task} owner={owner} selected={task.id === selected || task.key === selected}
          report={report} ownReport={ownReport} revision={revision} compactQueue={compactQueue} searchQuery={searchQuery}
          publicPreview={publicPreview} projectLabel={projectNames?.get(task.key?.split('-')[0])}
          showStatus={showStatus} profileReady={profileReady} actions={rowActions?.(task)} detailHref={rowHref?.(task)} />
      ))}
    </ol>
  )
}
