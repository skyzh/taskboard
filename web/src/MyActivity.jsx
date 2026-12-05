import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { ReportTime } from './ReportTime.jsx'
import { useLoadedPages } from './data.js'
import { LoadMore, ResourceStatus, profileName } from './shared.jsx'
import { EventRow } from './Work.jsx'
import { projectFilters } from './projectScope.js'

const providers = {
  github: 'GitHub',
  'local-file': 'Local file',
}

function SourceContext({ event }) {
  const { context } = event
  const provider = context && providers[context.source_kind]
  const source = provider === profileName(event.actor, event.actor_profile) ? null : provider
  if (!source && !context?.provider_at) return null
  return (
    <p className="activity-source-meta">
      {source && <span>{source}</span>}
      {context.provider_at && <span>Changed <ReportTime at={context.provider_at} /></span>}
    </p>
  )
}

export default function MyActivity({ revision, project }) {
  const page = useLoadedPages('/my-activity', { ...projectFilters(project), omit_deleted: true }, revision, { limit: 100, moreLimit: 20 })
  const errors = page.data?.source_errors || []
  return (
    <section className="panel my-activity" aria-labelledby="my-activity">
      <div className="page-heading"><h2 id="my-activity">My activity</h2></div>
      <ResourceStatus resource={page} label="your activity" />
      {errors.length > 0 && (
        <section className="activity-source-errors" aria-labelledby="activity-source-errors-title">
          <h3 id="activity-source-errors-title">Source updates unavailable</h3>
          <ul className="context-list">
            {errors.map(({ source_key: source, error, at }, index) => (
              <li key={index}>
                <strong>{source}</strong>
                {at && <> · <ReportTime at={at} /></>}
                <p>{error}</p>
              </li>
            ))}
          </ul>
        </section>
      )}
      {page.data?.items.length === 0 && <p className="section-message" role="status">No activity on tasks you own or watch.</p>}
      {page.data?.items.length > 0 && (
        <ol className="event-list" role="list">
          {page.data.items.map(event => (
            <EventRow key={event.id} event={event} showTask>
              <SourceContext event={event} />
              {event.goal_outcome_href && <BoardLink href={event.goal_outcome_href}>View Goal outcome</BoardLink>}
            </EventRow>
          ))}
        </ol>
      )}
      <LoadMore page={page} label="activity entries" />
    </section>
  )
}
