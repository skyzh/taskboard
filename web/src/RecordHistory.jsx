import React from 'react'
import { BoardLink, NavigationLabel, NavigationLink } from './BoardNavigation.jsx'
import { useLoadedPages, useResource } from './data.js'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { ReportTime, ReportTimeProvider } from './ReportTime.jsx'
import { InlineProfile, LoadMore, OutcomeNote, ResourceStatus, Status, eventHref, profileName } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

export function historyHref(currentHref, event = 'all') {
  const [anchor, query] = currentHref.split('?', 2)
  const params = new URLSearchParams(query)
  params.set('history', event)
  return `${anchor}?${params}`
}

function HistoryTimestamp({ at }) {
  const { formatDate, formatClock } = useTimeZone()
  return <time dateTime={at}>{formatDate(at)} at {formatClock(at)}</time>
}

function VersionTimeline({ timeline, currentHref, selected, ticketHistory }) {
  const events = timeline.data?.items ?? []
  const selectionOutsidePage = selected && timeline.data?.next_cursor != null && !events.some(event => event.id === selected.id)
  const time = at => ticketHistory ? <HistoryTimestamp at={at} /> : <ReportTime at={at} linked />
  return (
    <nav className="version-timeline" aria-label="Version timeline">
      <h2>Version timeline</h2>
      <ResourceStatus resource={timeline} label="version history" />
      {timeline.data && <>
        {events.length === 0 && <p className="section-message">
          {ticketHistory ? 'No brief changes recorded.' : 'No recorded activity yet.'}
        </p>}
        {selectionOutsidePage && <p className="event-meta">Selected version · {time(selected.at)}</p>}
        <ol>
          {events.map(event => (
            <li key={event.id}>
              <NavigationLink href={historyHref(currentHref, event.id)}
                aria-current={selected?.id === event.id ? 'location' : undefined}>
                <NavigationLabel>{event.label}</NavigationLabel>
                <small className={ticketHistory ? 'version-timeline-meta' : undefined}>
                  {time(event.at)}
                  {event.action !== 'deleted' && (ticketHistory
                    ? <InlineProfile name={profileName(event.actor, event.actor_profile) || 'Actor unavailable'}
                      avatarUrl={event.actor_profile?.avatar_url} />
                    : <> · {profileName(event.actor, event.actor_profile)}</>)}
                </small>
              </NavigationLink>
            </li>
          ))}
        </ol>
        <LoadMore page={timeline} label="recorded versions" />
      </>}
    </nav>
  )
}

function AdjacentVersions({ previous, next, currentHref }) {
  if (!previous && !next) return null
  return (
    <nav className="version-neighbors" aria-label="Adjacent versions">
      {previous && <NavigationLink href={historyHref(currentHref, previous.id)}>
        <NavigationLabel>Previous version</NavigationLabel><small><ReportTime at={previous.at} linked /></small>
      </NavigationLink>}
      {next && <NavigationLink href={historyHref(currentHref, next.id)}>
        <NavigationLabel>Next version</NavigationLabel><small><ReportTime at={next.at} linked /></small>
      </NavigationLink>}
    </nav>
  )
}

function VersionContent({ past, knowledge }) {
  return <>
    <h2>{past.title === null ? 'Title unavailable' : <MarkdownInline text={past.title} links={false} />}</h2>
    {!knowledge && past.state && <p><Status state={past.state} /></p>}
    {past.brief === null ? <p className="section-message">The description was not recorded for this version.</p>
      : <Markdown text={past.brief} />}
    {!knowledge && past.note && <section>
      <h3>Work summary</h3>
      <Markdown text={past.note} />
    </section>}
  </>
}

export default function RecordHistory({ record, currentHref, history, revision, knowledge }) {
  const base = `/tasks/${encodeURIComponent(record)}`
  const timeline = useLoadedPages(`${base}/activity`, knowledge ? {} : { view: 'brief-history' }, revision)
  const selected = history === 'all' ? (knowledge ? null : timeline.data?.items[0]?.id) : history
  const version = useResource(selected ? `${base}/history/${encodeURIComponent(selected)}${knowledge ? '' : '?view=brief-history'}`
    : null, revision)
  const past = version.data
  const versionTimeline = <VersionTimeline timeline={timeline} currentHref={currentHref} selected={past?.event} ticketHistory={!knowledge} />
  const selectedEvent = !knowledge && past && timeline.data?.items.find(event => event.id === past.event.id)
  const eventDetails = useResource(!knowledge && past && !selectedEvent ? `/activity/${past.event.id}` : null, revision)
  const event = selectedEvent || eventDetails.data
  if (!knowledge) return (
    <ReportTimeProvider>
      <section className="record-history record-history-layout ticket-history-layout" aria-label="Ticket history">
        <div className="ticket-version-main">
          <section aria-label="Ticket snapshot">
            <ResourceStatus resource={version} label="this version" />
            {past && <>
              <p className="event-meta">Read-only version · <HistoryTimestamp at={past.event.at} /></p>
              <VersionContent past={past} />
            </>}
          </section>
          {past && <section className="event-row ticket-version-event" aria-labelledby="selected-version-details">
            <h2 id="selected-version-details">Event details</h2>
            <p className="event-meta">
              <HistoryTimestamp at={past.event.at} />
              {past.event.actor && <> · {profileName(past.event.actor, past.event.actor_profile)}</>}
            </p>
            <p><BoardLink href={eventHref(past.event.id)}>{past.event.label}</BoardLink></p>
            <ResourceStatus resource={eventDetails} label="event details" />
            {past.event.action === 'deleted' ? <p>{past.event.note}</p> : event && <OutcomeNote event={event} />}
          </section>}
        </div>
        <aside className="panel ticket-version-context" aria-label="History navigation">
          {past && <AdjacentVersions previous={past.previous} next={past.next} currentHref={currentHref} />}
          {versionTimeline}
        </aside>
      </section>
    </ReportTimeProvider>
  )
  return (
    <ReportTimeProvider>
      <section className="record-history" aria-labelledby="record-history">
        <div className="page-heading">
          <h1 id="record-history">History for {record}</h1>
          <NavigationLink href={currentHref}><NavigationLabel>Back to current version</NavigationLabel></NavigationLink>
        </div>
        {history === 'all' ? versionTimeline : (
          <div className="record-history-layout">
            <div>
              <NavigationLink href={historyHref(currentHref)}><NavigationLabel>All versions</NavigationLabel></NavigationLink>
              <ResourceStatus resource={version} label="this version" />
              {past && <>
                <AdjacentVersions previous={past.previous} next={past.next} currentHref={currentHref} />
                <p className="event-meta">
                  Read-only version · <ReportTime at={past.event.at} /> · {profileName(past.event.actor, past.event.actor_profile)}
                  {' · '}<BoardLink href={eventHref(past.event.id)}>{past.event.label}</BoardLink>
                </p>
                <VersionContent past={past} knowledge />
              </>}
            </div>
            {versionTimeline}
          </div>
        )}
      </section>
    </ReportTimeProvider>
  )
}
