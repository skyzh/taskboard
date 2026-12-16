import React, { useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { request, useLoadedPages, useResource } from './data.js'
import { driFilter, groupChoices, matchesDri } from './driGroups.js'
import { goalTicketHref, goalsHref } from './projectScope.js'
import { useReportingLines } from './ReportingLines.jsx'
import { AssigneeAvatar, LastReported, ownerHref, Timestamp, profileName, ResourceStatus, Status, TaskLink } from './shared.jsx'

const types = {
  title: 'Title', text: 'Text', intro: 'DRI introduction', recent: 'DRI and recent work',
  ticket: 'Ticket', goal: 'Goal', work: 'Detailed work', goals: 'Goals',
}
const unavailable = <p>Unavailable in this project.</p>

function GoalProgress({ goal, activity }) {
  const history = activity.data?.items.find(item => item.key === goal.legacy_ticket)
  const reviews = (goal.reviews?.items || []).map(review => review.result).filter(Boolean)
  const updates = [
    ...reviews.map(result => ({ ...result, label: 'Review' })),
    ...(history?.outcomes || []).filter(item => !reviews.some(review => review.event_id === item.id))
      .map(result => ({ ...result, label: 'Progress' })),
  ].sort((a, b) => Date.parse(b.at) - Date.parse(a.at))
  return <>
    <ResourceStatus resource={activity} label="Goal progress" />
    {updates.length ? <ul>{updates.slice(0, 3).map(update => <li key={update.label + (update.event_id || update.id)}>
      <small>{update.label} · <Timestamp at={update.at} /></small>
      <p>{update.note || update.details}</p>
    </li>)}</ul> : activity.data && !activity.error && <p>No reviews or progress yet.</p>}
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
  return <>
    <h3>{goal ? <BoardLink href={goalTicketHref(block.ticket, project)}>{block.ticket} {item.title}</BoardLink>
      : <TaskLink id={item.id} reference={block.ticket} title={item.title} />}</h3>
    {goal ? <><p>{item.state}</p><GoalProgress goal={item} activity={activity} /></> : <Status state={item.state} />}
    {item.note && <p>{item.note}</p>}
  </>
}

function ShortList({ items, render }) {
  const [expanded, setExpanded] = useState(false)
  return <>
    <ul>{(expanded ? items : items.slice(0, 3)).map(render)}</ul>
    {items.length > 3 && <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      {expanded ? 'Show less' : 'Show all (' + items.length + ')'}
    </button>}
  </>
}

function Work({ entries, detailed }) {
  const items = entries.flatMap(entry => [
    ...entry.tasks.map(task => ({ entry, task })),
    ...entry.recent_outcomes.map(event => ({ entry, event })),
  ])
  if (!items.length) return <p>No recent work.</p>
  return <ShortList items={items} render={({ entry, task, event }, index) =>
    <li key={task ? task.key : 'outcome-' + event.id}>
      {detailed && entry !== items[index - 1]?.entry &&
        <div><strong>{entry.owner ? profileName(entry.owner, entry.profile) : 'Unassigned'}</strong></div>}
      {task ? <><Status state={task.state} /> <TaskLink id={task.id} reference={task.key} title={task.title} />
        {detailed && task.note && <p>{task.note}</p>}</>
        : <>Outcome · <TaskLink id={event.task_id} reference={event.task_key} title={event.task_title} /></>}
    </li>} />
}

function Content({ block, project, revision, lines, reports, goals, activity }) {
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
    const entry = reports.data?.items.find(match)
    const latest = entry?.tasks.filter(task => task.reported_progress?.at)
      .sort((a, b) => Date.parse(b.reported_progress.at) - Date.parse(a.reported_progress.at))[0]
    return <>
      <div className="highlight-profile">
        <AssigneeAvatar name={name} kind={profile.kind} url={profile.avatar_url} large />
        <div><h3>{name}</h3>
          <BoardLink href={ownerHref(dri, undefined, project)} aria-label={'View More about ' + name}>View More ↗</BoardLink>
        </div>
      </div>
      <p className="highlight-intro">{type === 'intro'
        ? [profile.role, profile.description].filter(Boolean).join('\n\n') || 'No introduction yet.'
        : profile.short_role || profile.role}</p>
      {reports.data && !reports.error ? <>
        {latest ? <LastReported task={latest} /> : <small>Last reported unknown</small>}
        {type === 'recent' && <Work entries={entry ? [entry] : []} />}
      </> : <ResourceStatus resource={reports} label="recent work" />}
    </>
  }
  const source = type === 'goals' ? goals : reports
  if (!source.data || source.error) return <ResourceStatus resource={source} label={types[type]} />
  const items = source.data.items.filter(match)
  const label = person ? profileName(dri, person.profile) : group ? groupChoices(rows).find(([id]) => id === filter)?.[1] : 'Whole project'
  if (!label) return unavailable
  return <>
    <h3>{types[type]}</h3><p>{label}</p>
    {!items.length ? <p>No matching records.</p> : type === 'goals' ? <ShortList items={items} render={goal => {
      const ticket = goal.ticket || goal.key
      return <li key={ticket || goal.goal_id}><BoardLink href={ticket ? goalTicketHref(ticket, project) : goalsHref(project, goal.goal_id)}>
        {goal.title || goal.summary}</BoardLink> · {goal.state}</li>
    }} /> : <Work entries={items} detailed />}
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
  const reports = useLoadedPages(has('intro', 'recent', 'work') ? '/reports' : null, has('work') ? { project } : { project, summary: true, view: 'all' }, revision, { loadAll: true })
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
      {editable && !editing && <button type="button" onClick={() => setDraft(page.data)}>Edit board</button>}</div>
    {!project ? <p>Choose a project to see its Highlights.</p> : <ResourceStatus resource={page} label="Highlights" />}
    {page.data && !page.error && <form onSubmit={save}>
      {editing && <div className="highlight-tools">
        <label>Add block<select value="" disabled={saving || blocks.length >= 100} onChange={e => add(e.target.value)}>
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
            <Content {...{ block, project, revision, lines, reports, goals, activity }} />}
        </article>)}</div>
    </form>}
  </section>
}
