import React, { useRef, useState } from 'react'
import { compareGoals } from './Goals.jsx'
import GoalRow from './GoalRow.jsx'
import { activityHeadline } from './workCopy.js'
import { Markdown } from './Markdown.jsx'
import { OwnerWorkLinks, ownerQueueHref, ReportOutcome } from './Reports.jsx'
import { groupOutcomes } from './Overview.jsx'
import { TaskRow } from './WorkRow.jsx'
import { BoardLink } from './BoardNavigation.jsx'
import { request, useLoadedPages, useResource } from './data.js'
import { driFilter, groupChoices, matchesDri } from './driGroups.js'
import { goalTicketHref, goalsHref, projectHref } from './projectScope.js'
import { useReportingLines } from './ReportingLines.jsx'
import { AssigneeAvatar, LastReported, ownerHref, Timestamp, profileName, ResourceStatus, TaskLink, eventHref, taskState } from './shared.jsx'

const types = {
  title: 'Title', text: 'Text', intro: 'DRI introduction', recent: 'DRI and recent work',
  ticket: 'Ticket', goal: 'Goal', work: 'Detailed work', goals: 'Goals',
}
const unavailable = <p>Unavailable in this project.</p>

function GoalProgress({ goal, activity }) {
  const history = activity.data?.items.find(item => item.key === (goal.ticket || goal.legacy_ticket))
  const reviews = (goal.reviews?.items || []).map(review => review.result).filter(Boolean)
  const shown = goal.latest_review?.note ? goal.latest_review.event_id : goal.assessment?.reason && goal.assessment.event_id
  const updates = [
    ...reviews.map(result => ({ ...result, label: 'Review' })),
    ...(history?.outcomes || []).filter(item => !reviews.some(review => review.event_id === item.id))
      .map(result => ({ ...result, label: 'Progress' })),
  ].filter(item => !shown || (item.event_id || item.id) !== shown).sort((a, b) => Date.parse(b.at) - Date.parse(a.at))
  return <>
    <ResourceStatus resource={activity} label="Goal progress" />
    {updates.length ? <ul>{updates.slice(0, 3).map(update => <li key={update.label + (update.event_id || update.id)}>
      <BoardLink className="highlight-date" href={eventHref(update.event_id || update.id)}>
        {update.label} · <Timestamp compact at={update.at} />
      </BoardLink>{' '}<span>{update.note || update.details}</span>
    </li>)}</ul> : null}
  </>
}

function RecentActivity({ ticket, revision }) {
  const page = useLoadedPages('/tasks/' + ticket + '/activity', {}, revision, { limit: 3 })
  return <>
    <ResourceStatus resource={page} label="recent activity" />
    {page.data?.items.length > 0 && <ul className="highlight-activity">{page.data.items.map(event =>
      <li key={event.id}><BoardLink href={eventHref(event.id)}>
        <Timestamp compact at={event.at} /> {activityHeadline(event)}
      </BoardLink></li>)}</ul>}
  </>
}

function Record({ block, project, revision, activity }) {
  const goal = block.type === 'goal'
  const valid = block.ticket?.startsWith(project + '-') && /^[A-Z][A-Z0-9]*-[1-9]\d*$/.test(block.ticket)
  const page = useResource(valid ? '/tasks/' + block.ticket + (goal ? '/goal' : '') : null, revision)
  if (!valid || page.error?.status === 404 || page.error?.status === 403) return unavailable
  if (!page.data || page.error) return <ResourceStatus resource={page} label={types[block.type]} />
  const item = goal ? page.data.goal || page.data : page.data.task
  if (!item) return unavailable
  if (!goal) return <>
    <h3 className="highlight-kind">Task</h3>
    <ul><TaskRow task={{ ...item, key: block.ticket }} report="summary" hideUnknownProgress /></ul>
    <RecentActivity ticket={block.ticket} revision={revision} />
  </>
  const next = item.schedules?.filter(schedule => schedule.state === 'active' && schedule.next_at)
    .sort((a, b) => Date.parse(a.next_at) - Date.parse(b.next_at))[0]
  return <>
    <h3 className="highlight-kind">Goal</h3>
    <ul className="goal-activity-list"><GoalRow goal={item} heading="h4" showState showAssessmentNote
      href={goalTicketHref(block.ticket, project)} /></ul>
    {item.description && <Markdown text={item.description} />}
    {item.completion_check && <><strong>Completion check</strong><Markdown text={item.completion_check} /></>}
    {item.latest_review?.at && item.assessment?.reason && item.assessment.reason !== item.latest_review.note &&
      <p>{item.assessment.reason}</p>}
    {item.assessment?.next_action && <p>Next action · {item.assessment.next_action}</p>}
    {next && <p>Next {next.action} · <Timestamp at={next.next_at} /></p>}
    {item.linked_work?.length > 0 && <><strong>Linked work</strong><ul>{item.linked_work.map(work =>
      <li key={work.ticket}><TaskLink id={work.ticket} reference={work.ticket} title={work.title} /></li>)}</ul></>}
    <GoalProgress goal={item} activity={activity} />
  </>
}

function More({ count, href }) {
  return count > 0 && <BoardLink href={href}>More ({count})</BoardLink>
}

function Work({ entries, project, detailed = false }) {
  const tasks = entries.flatMap(entry => entry.tasks)
  const groups = entries.map(entry => ({ entry, outcomes: [...groupOutcomes(entry.recent_outcomes).values()] }))
  const outcomes = groups.flatMap(group => group.outcomes)
  const visible = tasks.slice(0, outcomes.length ? 2 : 3)
  const events = outcomes.slice(0, 3 - visible.length)
  if (!visible.length && !events.length) return <p>No recent work.</p>
  return <>
    <ul>{visible.map(task => <TaskRow key={task.key} task={task} report="summary" owner={detailed} hideUnknownProgress />)}
      {events.map(([event]) => <ReportOutcome key={event.id} event={event} anchor={false} />)}
    </ul>
    {groups.map(({ entry, outcomes }) => {
      const remaining = (entry.task_count ?? entry.tasks.length) - entry.tasks.filter(task => visible.includes(task)).length
        + outcomes.filter(group => !events.includes(group)).length
      if (!remaining) return null
      return <div key={entry.owner || 'unassigned'}>
        {detailed && <>{entry.owner ? profileName(entry.owner, entry.profile) : 'Unassigned'} · </>}
        <More count={remaining} href={entry.owner ? ownerHref(entry.owner, undefined, project) : projectHref('#section=queue-heading', project)} />
      </div>
    })}
  </>
}

function OwnerLinks({ owner, name, entry, project }) {
  return <div className="owner-links">
    <BoardLink href={ownerQueueHref(owner, project)}>Tasks</BoardLink>
    <BoardLink href={goalsHref(project, null, { agent: owner })}>Goals</BoardLink>
    <BoardLink href={ownerHref(owner, 'outcomes-title', project)}>Outcomes</BoardLink>
    <BoardLink href={projectHref('#activity?' + new URLSearchParams({ actor: owner, detail: 'all' }), project)}>Activity</BoardLink>
    {entry && <OwnerWorkLinks owner={owner} counts={entry.task_counts} project={project} summary />}
    <BoardLink href={ownerHref(owner, undefined, project)} aria-label={'View More about ' + name}>View More</BoardLink>
  </div>
}

function Content({ block, project, revision, lines, reports, summary, goals, activity }) {
  const { type, text, dri, dri_group: group } = block
  if (block.unavailable) return unavailable
  if (type === 'title') return <h2>{text}</h2>
  if (type === 'text') return <p>{text}</p>
  if (type === 'goal' || type === 'ticket') return <Record {...{ block, project, revision, activity }} />
  if (!lines.data || lines.error) return <ResourceStatus resource={lines} label="project members" />
  const rows = lines.data.items
  const person = rows.find(row => row.key === dri)
  if (dri && !person) return unavailable
  const filter = group ? 'group:' + group : dri
  const match = item => matchesDri(filter, rows, item.owner, project)
  if (type === 'intro' || type === 'recent') {
    if (!person) return unavailable
    const { profile } = person
    const name = profileName(dri, profile)
    const role = profile.short_role || profile.role
    const intro = [profile.role !== role && profile.role, profile.description].filter(Boolean).join('\n\n')
    const entry = summary.data?.items.find(match)
    const latest = entry?.tasks.filter(task => taskState(task) === 'in_progress' && task.reported_progress?.id && task.reported_progress.at)
      .sort((a, b) => Date.parse(b.reported_progress.at) - Date.parse(a.reported_progress.at))[0]
    return <>
      <div className="highlight-profile">
        <AssigneeAvatar name={name} kind={profile.kind} url={profile.avatar_url} large />
        <div><h3>{name}</h3>
          {role && <span className="highlight-intro">{role}</span>}
        </div>
      </div>
      {type === 'intro' && (intro || !role) && <p className="highlight-intro">{intro || 'No introduction yet.'}</p>}
      {summary.data && !summary.error ? <>
        {latest && <LastReported task={latest} />}
        {type === 'recent' && <Work project={project} entries={entry ? [entry] : []} />}
      </> : <ResourceStatus resource={summary} label="recent work" />}
      <OwnerLinks owner={dri} name={name} entry={entry} project={project} />
    </>
  }
  const source = type === 'goals' ? goals : reports
  if (!source.data || source.error) return <ResourceStatus resource={source} label={types[type]} />
  const items = source.data.items.filter(match)
  if (type === 'goals') items.sort(compareGoals)
  const label = person ? profileName(dri, person.profile) : group ? groupChoices(rows).find(([id]) => id === filter)?.[1] : 'Whole project'
  if (!label) return unavailable
  const manager = group?.startsWith('reports:') && rows.find(row => 'reports:' + row.key === group)
  const managerName = manager && profileName(manager.key, manager.profile)
  return <>
    <h3>{types[type]}</h3>
    {manager ? items.length > 0 && <p>Reports to{' '}
      <AssigneeAvatar name={managerName} kind="human" url={manager.profile?.avatar_url} /> {managerName}
    </p> : <p>{label}</p>}
    {!items.length ? <p>No matching records.</p> : type === 'goals' ? <>
      <ul className="goal-activity-list">{items.slice(0, 3).map(goal => {
        const ticket = goal.ticket || goal.key
        return <GoalRow key={ticket || goal.goal_id} goal={goal} heading="h4" showState showAssessmentNote
          href={ticket ? goalTicketHref(ticket, project) : goalsHref(project, goal.goal_id)} />
      })}</ul>
      <More count={items.length - 3} href={dri ? ownerHref(dri, undefined, project) : goalsHref(project, null, { agent: filter, status: 'all' })} />
    </> : <Work entries={items} project={project} detailed />}
  </>
}

function Fields({ block, rows, update }) {
  const { type, width, dri, dri_group: group } = block
  const collection = type === 'work' || type === 'goals'
  const selection = group ? 'group:' + group : dri || ''
  const options = rows.map(row => [row.key, profileName(row.key, row.profile)])
  if (collection) options.unshift(...groupChoices(rows))
  return <>
    <label>Width<select value={width} onChange={e => update({ ...block, width: Number(e.target.value) })}>
      <option value="1">One third</option><option value="2">Two thirds</option><option value="3">Full width</option>
    </select></label>
    {block.unavailable ? unavailable : type === 'title' || type === 'text'
      ? <label>{types[type]}<textarea required maxLength={type === 'title' ? 200 : 4000} rows={type === 'title' ? 1 : 4} value={block.text} onChange={e => update({ ...block, text: e.target.value })} /></label>
      : type === 'ticket' || type === 'goal'
        ? <label>{types[type]} key<input required value={block.ticket} onChange={e => update({ ...block, ticket: e.target.value.toUpperCase() })} /></label>
        : <label>{collection ? 'Scope' : 'DRI'}<select required={!collection} value={selection}
            onChange={e => update({ id: block.id, type, width, ...driFilter(e.target.value, 'dri') })}>
          <option value="">{collection ? 'Whole project' : 'Choose a DRI'}</option>
          {selection && !options.some(([value]) => value === selection) && <option value={selection} disabled>Unavailable</option>}
          {options.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
        </select></label>}
  </>
}

export default function Highlights({ project, revision, human }) {
  const path = project && '/projects/' + encodeURIComponent(project) + '/highlights'
  const page = useResource(path, revision)
  const [draft, setDraft] = useState(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const drag = useRef(null)
  const editable = human && page.data?.editable
  const editing = editable && Boolean(draft)
  const blocks = (editing ? draft : page.data)?.blocks || []
  const has = (...types) => blocks.some(block => !block.unavailable && types.includes(block.type))
  const lines = useReportingLines(project, revision, Boolean(project && (editing || has('intro', 'recent', 'work', 'goals'))))
  const activity = useResource(has('goal') ? '/reports/goal-activity?project=' + encodeURIComponent(project) : null, revision)
  const summary = useLoadedPages(has('intro', 'recent') ? '/reports' : null, { project, summary: true, view: 'all' }, revision, { loadAll: true })
  const reports = useLoadedPages(has('work') ? '/reports' : null, { project }, revision, { loadAll: true })
  const goals = useResource(has('goals') ? '/goals?project=' + encodeURIComponent(project) : null, revision)
  const stale = editing && draft.revision !== page.data.revision
  function change(next) {
    setDraft({ ...draft, blocks: next })
    setError('')
  }
  function move(from, to) {
    if (from == null || from === to) return
    const next = blocks.slice()
    next.splice(to, 0, ...next.splice(from, 1))
    change(next)
  }
  function add(type) {
    const block = { id: crypto.randomUUID(), type, width: type === 'title' || type === 'text' ? 3 : 1 }
    if (type === 'title' || type === 'text') block.text = ''
    if (type === 'goal' || type === 'ticket') block.ticket = project + '-'
    change([...blocks, block])
    requestAnimationFrame(() => document.getElementById('highlight-' + block.id)?.querySelector('label:last-of-type :is(input,textarea,select)')?.focus())
  }
  async function save(event) {
    event.preventDefault()
    if (!editing || stale || saving) return
    setSaving(true)
    try {
      await request(path, { method: 'PUT', body: { revision: draft.revision, blocks } })
      setDraft(null)
      setError('')
      page.retry()
    } catch (failure) {
      if (failure.status === 409) page.retry()
      setError(failure.message)
    } finally {
      setSaving(false)
    }
  }
  return <section className="reports highlights" aria-labelledby="reports">
    <div className="page-heading"><h1 id="reports">Highlights</h1>
      {editable && !editing && <a href="#highlight-editor" onClick={event => {
        event.preventDefault()
        setDraft(page.data)
      }}>Edit board</a>}</div>
    {!project ? <p>Choose a project to see its Highlights.</p> : <ResourceStatus resource={page} label="Highlights" />}
    {page.data && !page.error && <form onSubmit={save}>
      {editing && <div id="highlight-editor" className="highlight-tools">
        <label>Add block<select autoFocus value="" disabled={saving || blocks.length >= 100} onChange={e => add(e.target.value)}>
          <option disabled value="">Choose a block</option>
          {Object.entries(types).map(([type, name]) => <option key={type} value={type}>{name}</option>)}
        </select></label>
        <button type="button" disabled={saving} onClick={() => { setDraft(null); setError('') }}>Cancel</button>
        <button type="submit" disabled={saving || stale}>Save board</button>
      </div>}
      {stale ? <p role="alert">This board changed. Cancel to load the latest layout before editing again.</p> : error && <p role="alert">{error}</p>}
      {!blocks.length && <p>{editing ? 'Add a block to start your layout.' : 'No highlights yet.'}</p>}
      <div className="highlight-grid">{blocks.map((block, index) =>
        <article key={block.id} id={'highlight-' + block.id} data-type={block.type} style={{ '--span': block.width }}
          onDragOver={event => { if (editing) event.preventDefault() }}
          onDrop={event => { event.preventDefault(); if (editing && !saving) move(drag.current, index) }}>
          {editing && <fieldset disabled={saving}>
            <legend draggable onDragStart={e => { drag.current = index; e.dataTransfer.setData('text/plain', block.id) }}
              onDragEnd={() => { drag.current = null }}>⠿ {types[block.type]}</legend>
            <Fields block={block} rows={lines.data?.items || []} update={next => change(blocks.with(index, next))} />
            <div className="highlight-tools">
              <button type="button" disabled={!index} onClick={() => move(index, index - 1)}>Earlier</button>
              <button type="button" disabled={index === blocks.length - 1} onClick={() => move(index, index + 1)}>Later</button>
              <button type="button" onClick={() => change(blocks.filter(item => item !== block))}>Remove</button>
            </div>
          </fieldset>}
          {(!editing || (!block.unavailable && !['title', 'text', 'ticket', 'goal'].includes(block.type))) &&
            <Content {...{ block, project, revision, lines, reports, summary, goals, activity }} />}
        </article>)}</div>
    </form>}
  </section>
}
