import React, { useEffect, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { GoalForm } from './DriGoal.jsx'
import { GoalListRow } from './Goals.jsx'
import { goalsHref, goalTicketHref } from './projectScope.js'
import { ownerHref, TaskLink } from './shared.jsx'

const profileAnchors = {
  'standing-goal': 'dri-standing-goal-title',
  goal: 'dri-goal-title',
  milestone: 'dri-milestones-title',
}

function ProfileGoalRows({ entry, owner, project, signedIn, grouped, editable, onChanged }) {
  const [editing, setEditing] = useState(null)
  const [advisory, setAdvisory] = useState('')
  const returnFocus = useRef(null)
  const addStanding = useRef(null)
  const rows = entry.goal_rows || []
  const anchored = new Set()
  const legacy = { 'standing-goal': entry.standing_goal, goal: entry.goal }
  const explicitStanding = Array.isArray(entry.standing_goals)
  const route = { agent: owner }
  useEffect(() => {
    if (!editing && returnFocus.current) {
      returnFocus.current.focus()
      returnFocus.current = null
    }
  }, [editing])

  function edit(event, next) {
    if (explicitStanding && next.mode === 'standing-goal') returnFocus.current = event.currentTarget
    setEditing(next)
  }

  function saved(message, retired) {
    if (retired && explicitStanding && editing.mode === 'standing-goal') returnFocus.current = addStanding.current
    setEditing(null)
    setAdvisory(message)
    onChanged()
  }

  const form = () => <GoalForm goal={editing.goal} mode={editing.mode} project={project} explicitStanding={explicitStanding}
    onCancel={() => setEditing(null)} onSaved={saved} />

  return <>
    {advisory && <p className="section-message" role="status">{advisory}</p>}
    {rows.length > 0 ? <ul className="goal-activity-list" role="list" aria-label="Goals">
      {rows.map(goal => {
        const ticket = goal.ticket || goal.key
        const key = goal.goal_id || ticket
        const mode = goal.profile_mode
        const title = goal.profile_summary || goal.title || goal.summary
        let profileGoal = legacy[mode]
        if (mode === 'standing-goal' && explicitStanding) profileGoal = entry.standing_goals.find(item => item.ticket === ticket)
        if (mode === 'milestone') profileGoal = entry.milestones?.find(item => item.summary === title)
        const headingId = !grouped && mode && !anchored.has(mode) ? profileAnchors[mode] : undefined
        anchored.add(mode)
        return <GoalListRow key={key} goal={goal} signedIn={signedIn} original={!goal.goal_id}
          heading={grouped ? 'h4' : 'h3'} headingId={headingId}
          href={ticket ? goalTicketHref(ticket, project, route)
            : goal.goal_id ? goalsHref(project, goal.goal_id, route) : undefined}>
          {goal.linked_work?.length > 0 && <ul className="context-list" aria-label="Linked tickets">
            {goal.linked_work.map(item => <li key={item.ticket}>
              <TaskLink reference={item.ticket} title={item.title} />
            </li>)}
          </ul>}
          {editable && profileGoal && (!editing || (explicitStanding && mode === 'standing-goal')) && <button type="button"
            hidden={Boolean(editing)} aria-label={`Edit ${title}`}
            onClick={event => edit(event, { key, mode, goal: profileGoal })}>Edit</button>}
          {editing && editing.key === key && form()}
        </GoalListRow>
      })}
    </ul> : <p className="section-message">No goals in this project.</p>}
    {editable && (!editing || explicitStanding) && <div className="dri-goal-actions">
      {(explicitStanding || !entry.standing_goal) && <button ref={addStanding} type="button" hidden={Boolean(editing)}
        onClick={event => edit(event, { mode: 'standing-goal' })}>
        {explicitStanding ? 'Add standing goal' : 'Set standing goal'}
      </button>}
      {!editing && <button type="button" onClick={() => setEditing({ mode: 'milestone' })}>Add milestone</button>}
    </div>}
    {editing && !editing.key && form()}
  </>
}

export default function AssigneeGoals({ entry, owner, project, allProjects, names, signedIn, editable, onChanged }) {
  return <section className="feed-section" aria-labelledby="profile-goals-title">
    <h2 id="profile-goals-title" tabIndex={-1}>Goals</h2>
    {allProjects ? <div id="profile-project-goals" tabIndex={-1}>
      {entry.project_goals.map(group => <section key={group.project} aria-labelledby={`profile-goals-${group.project}`}>
        <h3 id={`profile-goals-${group.project}`}><BoardLink href={ownerHref(owner, undefined, group.project)}>
          {names.get(group.project) || group.project}
        </BoardLink></h3>
        <ProfileGoalRows entry={group} owner={owner} project={group.project} signedIn={signedIn} grouped />
      </section>)}
    </div> : <ProfileGoalRows entry={entry} owner={owner} project={project} signedIn={signedIn}
      editable={editable} onChanged={onChanged} />}
  </section>
}
