import React, { useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { ArrowLeft, ArrowRight, Check, CircleX, Clock, MessageSquare, Play, Reply } from 'lucide-react'
import { useLoadedPages } from './data.js'
import InlineMedia from './InlineMedia.jsx'
import { MarkdownInline } from './Markdown.jsx'
import { eventHref, LoadMore, peerRequestLabels, profileName, ResourceStatus, taskHref, TaskLink } from './shared.jsx'
import { RequestParticipant } from './RequestMetadata.jsx'
import { ReportTime } from './ReportTime.jsx'
import SegmentedControl from './SegmentedControl.jsx'

const displayModes = [
  { value: 'compact', label: 'Compact' },
  { value: 'verbose', label: 'Verbose' },
]

const phases = {
  asked: ['Asked', MessageSquare],
  waiting: ['Waiting', Clock],
  in_progress: ['In progress', Play],
  start_unconfirmed: ['Start unconfirmed', Clock],
  acknowledgment: ['Ready to acknowledge', Reply],
  done: ['Done', Check, true],
  canceled: ['Canceled', CircleX, true],
  superseded: [peerRequestLabels.superseded, CircleX, true],
  closed_without_response: [peerRequestLabels.closed_without_response, CircleX, true],
  closed: [peerRequestLabels.closed, CircleX, true],
}

function RequestParticipants({ item, verbose, nextOwner, selfRequest }) {
  const asker = profileName(item.requester, item.requester_profile) || 'Asker unavailable'
  const responder = profileName(item.recipient, item.recipient_profile) || 'Responder unavailable'
  const responded = Boolean(item.response || item.responded)
  const Arrow = responded ? ArrowLeft : ArrowRight
  const nameClassName = verbose ? undefined : 'request-person-name'
  let description = responded ? `Response from ${responder} to ${asker}` : `Request from ${asker} to ${responder}`
  if (selfRequest) description = responded ? `Response to self-request by ${asker}` : `Self-request by ${asker}`
  return (
    <div className="request-participants">
      <span className="visually-hidden">{description}</span>
      <span className="request-participant-pair" aria-hidden="true" title={nextOwner}>
        <RequestParticipant className="request-person" nameClassName={nameClassName} fallback={asker}
          identity={item.requester} profile={item.requester_profile} showAvatar={!verbose || Boolean(item.requester)} />
        {!selfRequest && <>
          <Arrow size={13} />
          <RequestParticipant className="request-person" nameClassName={nameClassName} fallback={responder}
            identity={item.recipient} profile={item.recipient_profile} showAvatar={!verbose || Boolean(item.recipient)} />
        </>}
      </span>
    </div>
  )
}

function RequestRow({ item, viewer, publicPreview, verbose, projectLabel }) {
  const [status, Icon, terminal] = phases[item.phase] || ['Status unavailable', MessageSquare]
  const responseHref = item.response ? eventHref(item.response.id) : null
  const canReviewResponse = item.phase === 'acknowledgment' && item.next_owner && viewer?.id === item.next_owner
  const rowClass = terminal ? 'request-row request-terminal' : 'request-row'
  const selfRequest = !publicPreview && Boolean(item.requester && item.requester === item.recipient)
  const nextOwner = item.next_owner && (!selfRequest || item.next_owner !== item.requester)
    ? `Next for ${profileName(item.next_owner, item.next_owner_profile)}` : undefined
  if (verbose) {
    const pulls = item.pull_urls || []
    const canceled = ['canceled', 'closed_without_response'].includes(item.phase)
    const statusLabel = canceled && !item.response ? 'Canceled without a response' : status
    return (
      <li className={rowClass}>
        <div className="request-details">
          <div className="request-state">
            <span className="request-status">
              <InlineMedia><Icon size={14} aria-hidden="true" focusable="false" /></InlineMedia>{statusLabel}
            </span>
            {projectLabel && <span className="report-project-label">{projectLabel}</span>}
            {item.at && <ReportTime at={item.at} />}
          </div>
          <RequestParticipants item={item} verbose selfRequest={selfRequest} />
          {item.request_key && (
            <div className="request-row-line request-row-title">
              <BoardLink href={taskHref(item.request_key, item.request_key)}>
                <span className="ticket-id">{item.request_key}</span>
                {item.request_title && <> <MarkdownInline text={item.request_title} links={false} /></>}
              </BoardLink>
            </div>
          )}
          <div className="request-row-line request-row-title">
            <TaskLink id={item.source_id} reference={item.source_key} title={item.source_title}
              publicHref={publicPreview ? item.public_url || null : undefined} />
          </div>
          {nextOwner && <span className="request-owner">{nextOwner}</span>}
          {(pulls.length > 0 || responseHref || item.resolution) && (
            <div className="request-row-line">
              {pulls.map(url => (
                <BoardLink key={url} href={url}>
                  {pulls.length === 1 ? 'Pull request' : url.replace('https://github.com/', '').replace('/pull/', '#')}
                </BoardLink>
              ))}
              {responseHref && <BoardLink href={responseHref}>{canReviewResponse ? 'Review response' : 'Response'}</BoardLink>}
              {item.resolution && <BoardLink href={eventHref(item.resolution.id)}>{canceled ? 'Cancellation record' : `${status} record`}</BoardLink>}
            </div>
          )}
        </div>
      </li>
    )
  }

  const summary = item.request_title || item.source_title
  const label = summary ? <MarkdownInline text={summary} links={false} />
    : item.request_key ? <span className="ticket-id">{item.request_key}</span> : 'Request'
  const requestHref = publicPreview ? item.public_url
    : taskHref(item.request_key ?? item.source_id, item.request_key ?? item.source_key)
  return (
    <li className={rowClass}>
      <div className="request-summary">
        <div className="request-summary-title request-row-title">
          <Icon size={14} aria-hidden="true" />
          {requestHref
            ? <BoardLink className="request-summary-text" href={requestHref} title={summary}>{label}</BoardLink>
            : <span className="request-summary-text">{label}</span>}
          {projectLabel && <span className="report-project-label">{projectLabel}</span>}
        </div>
        <div className="request-summary-meta">
          <RequestParticipants item={item} nextOwner={nextOwner} selfRequest={selfRequest} />
          {item.at && <span className="request-summary-age"><ReportTime at={item.at} linked /></span>}
        </div>
        <span className="relative-time-accessible">{status}</span>
        {nextOwner && <span className="visually-hidden">{nextOwner}</span>}
      </div>
      {canReviewResponse && responseHref && <BoardLink className="request-action" href={responseHref}>Review response</BoardLink>}
    </li>
  )
}

function snapshotRows({ reviews, waits, responses }, profiles) {
  const reviewPhases = { planned: 'asked', running: 'in_progress', start_unconfirmed: 'start_unconfirmed' }
  const rows = [
    ...reviews.filter(item => !item.linked_request).map(item => ({
      ...item, review: true, phase: reviewPhases[item.execution_state ?? item.state] || 'asked',
    })),
    ...waits.map(item => ({ ...item, phase: 'waiting' })),
    ...responses.map(item => ({ ...item, phase: 'done', responded: true, requester: item.recipient, recipient: item.responder })),
  ]
  return rows.map(item => {
    const recipientProfile = profiles?.get(item.recipient?.toLowerCase())
    return {
      id: `${item.phase}:${item.id}`,
      at: item.at,
      phase: item.phase,
      responded: item.responded,
      review: item.review,
      requester: item.requester,
      requester_profile: profiles?.get(item.requester?.toLowerCase()),
      recipient: item.recipient,
      recipient_profile: recipientProfile,
      next_owner: item.phase === 'done' ? null : item.recipient,
      next_owner_profile: recipientProfile,
      source_id: item.task_id,
      source_key: item.task_key,
      source_title: item.task_title,
      public_url: item.public_url,
    }
  }).sort((left, right) => (right.at || '').localeCompare(left.at || ''))
}

export function QueuedAsksContent({ project, grouped, page, snapshot, snapshotProfiles, viewer, projectNames }) {
  const [mode, setMode] = useState('compact')
  const items = snapshot ? snapshotRows(snapshot, snapshotProfiles) : page?.data?.items
  if (items?.length === 0 && (snapshot || (!page.error && !page.retryError))) return null

  const headingId = grouped ? `request-log-${project}` : 'request-log-title'
  const Heading = grouped ? 'h3' : 'h2'
  return (
    <section className="queued-asks" aria-labelledby={headingId}>
      <div className="request-log-heading">
        <Heading id={headingId}>Peer Asks</Heading>
        <SegmentedControl label="Peer Asks display" value={mode} options={displayModes} onChange={setMode}
          className={items?.length ? '' : 'request-log-display-placeholder'} />
      </div>
      {page && <ResourceStatus resource={page} label="peer asks" />}
      {items?.length > 0 && (
        <ul className="report-outcomes request-log" aria-label="Requests" role="list" data-mode={mode}>
          {items.map(item => <RequestRow key={item.id} item={item} viewer={viewer}
            publicPreview={Boolean(snapshot)} verbose={mode === 'verbose'}
            projectLabel={projectNames?.get(item.source_key?.split('-')[0])} />)}
        </ul>
      )}
      {page && <LoadMore page={page} label="requests" />}
    </section>
  )
}

export default function QueuedAsks({ revision, project, grouped, viewer, projectNames }) {
  const page = useLoadedPages('/reports/request-log', projectNames ? { scope: 'all' } : { project }, revision, { limit: 10 })
  return <QueuedAsksContent project={project} grouped={grouped} page={page} viewer={viewer} projectNames={projectNames} />
}
