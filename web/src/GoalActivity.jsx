import React from 'react'
import { ReportTime } from './ReportTime.jsx'
import { BoardLink } from './BoardNavigation.jsx'
import { MarkdownInline } from './Markdown.jsx'
import { eventHref, taskHref } from './shared.jsx'

export default function GoalActivityEvidence({ goal }) {
  return <section className="goal-section schedule-panel" aria-label="Goal activity history">
    <h2>Goal activity</h2>
    <dl className="goal-activity-counts">
      <div><dt>Starts</dt><dd>{goal.starts}</dd></div>
      <div><dt>Completed checks</dt><dd>{goal.completed_checks}</dd></div>
      {goal.kind === 'standing' && <div><dt>Standing-goal offers</dt><dd>{goal.idle_offers ?? 'Unmeasured'}</dd></div>}
      <div><dt>Last completed check</dt><dd>{goal.last_completed_at
        ? <ReportTime at={goal.last_completed_at} /> : 'None recorded'}</dd></div>
    </dl>
    {goal.outcomes.length > 0 && <details>
      <summary>Recent completed checks</summary>
      <ol className="goal-activity-outcomes" aria-label={`Check outcomes for ${goal.key}`} role="list">
        {goal.outcomes.map(outcome => <li key={outcome.id}>
          <BoardLink href={eventHref(outcome.id)}><ReportTime at={outcome.at} linked /></BoardLink>
          {outcome.note && <span><MarkdownInline text={outcome.note} links={false} /></span>}
        </li>)}
      </ol>
      {goal.completed_checks > goal.outcomes.length && <p className="report-note">
        Showing the latest {goal.outcomes.length} checks. <BoardLink href={taskHref(goal.key)}>View the original goal ticket</BoardLink>
      </p>}
    </details>}
  </section>
}
