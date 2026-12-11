import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { BackLink, BoardLink, NavigationLabel, NavigationLink, useBoardNavigation, useContentTitle } from './BoardNavigation.jsx'
import { queryPath, request, useLoadedPages, useResource } from './data.js'
import EditToggle from './EditToggle.jsx'
import { useFieldGuidance } from './FieldGuidance.jsx'
import { KnowledgePlacement, KnowledgeReconciliation, KnowledgeStageApply } from './KnowledgeMaintenance.jsx'
import KnowledgeRelationships from './KnowledgeRelationships.jsx'
import GlobalKnowledgeGraph from './GlobalKnowledgeGraph.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { PublicKnowledgeAttachments } from './PublicKnowledge.jsx'
import RecordHistory, { historyHref } from './RecordHistory.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import { ReportTime } from './ReportTime.jsx'
import { AssigneeAvatar, EvidenceLinks, LoadMore, ResourceStatus, Status, Timestamp, eventHref, useSignInHref, taskHref } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

export function entryHref(key, listHref) {
  return knowledgeRecordHref(listHref, 'entry', key)
}

function knowledgeRecordHref(listHref, kind, key) {
  const params = new URLSearchParams(listHref?.split('?', 2)[1])
  if (listHref === '#knowledge') params.set('scope', 'all')
  params.set(kind, key)
  return '#knowledge?' + params
}

export function knowledgeListHref(search, { order, project } = {}) {
  const params = new URLSearchParams()
  if (search) params.set('q', search)
  if (order === 'updated') params.set('order', order)
  if (project) params.set('project', project)
  return params.size ? `#knowledge?${params}` : '#knowledge'
}

function KnowledgeCreate({ projects, active, revision, onCreated }) {
  const navigate = useBoardNavigation()
  const lengthHelpId = useId()
  const areaHelpId = useId()
  const [open, setOpen] = useState(false)
  const [selectedProject, setSelectedProject] = useState('')
  const [selectedArea, setSelectedArea] = useState('')
  const [title, setTitle] = useState('')
  const [brief, setBrief] = useState('')
  const project = projects.find(item => item.prefix === selectedProject)?.prefix ?? projects[0]?.prefix
  const { data: guidance } = useFieldGuidance(active ? project : null, revision)
  const directory = useResource(active && open && project ? queryPath('/knowledge/areas', { project }) : null, revision)
  const areas = directory.data?.areas.filter(item => item.available) ?? []
  const area = areas.find(item => item.path === selectedArea)?.path || ''
  const recommendation = guidance?.knowledge_writing_recommendation
  const mutation = useTransitionRequest(({ id, placement_advisory }) => {
    setSelectedArea('')
    setTitle('')
    setBrief('')
    onCreated(id, placement_advisory)
    navigate(entryHref(id))
  })
  const longBrief = recommendation && [...brief.trim()].length > recommendation && !mutation.feedback?.confirmTextLength
  const canCreate = project && title.trim() && brief.trim() && !mutation.blocked
  const warnUnfiled = !area && Boolean(title.trim() || brief.trim())

  function submit(event) {
    event.preventDefault()
    if (!canCreate) return
    return mutation.submit('/knowledge', { project, title: title.trim(), brief: brief.trim(), ...(area && { area }) })
  }

  return (
    <details className="panel knowledge-create" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>New knowledge entry</summary>
      <form className="ownership-form" onSubmit={submit}
        data-reload-blocked={Boolean(mutation.blocked || title || brief || area)}>
        <label>Project
          <select name="project" value={project} disabled={mutation.blocked}
            onChange={event => {
              setSelectedProject(event.currentTarget.value)
              setSelectedArea('')
            }}>
            {projects.map(project => <option key={project.prefix} value={project.prefix}>{project.title}</option>)}
          </select>
        </label>
        <label>Area
          <select name="area" value={area} disabled={mutation.blocked} onChange={event => setSelectedArea(event.target.value)}>
            <option value="">Unfiled</option>
            {areas.map(item => <option key={item.path} value={item.path}>{item.path}</option>)}
          </select>
        </label>
        <ResourceStatus resource={directory} label="Knowledge areas" />
        <label>Title
          <input value={title} onChange={event => setTitle(event.target.value)} required disabled={mutation.blocked} />
        </label>
        <label>Brief
          <textarea value={brief} onChange={event => setBrief(event.target.value)}
            aria-describedby={longBrief ? lengthHelpId : undefined}
            rows={5} required disabled={mutation.blocked} />
        </label>
        {longBrief && <p className="field-guidance-help" id={lengthHelpId}>
          This brief exceeds the recommended length of {recommendation.toLocaleString()} characters.
        </p>}
        {warnUnfiled && <p id={areaHelpId} role="note">This entry will be unfiled. You can file it from the entry later.</p>}
        <button type="submit" disabled={!canCreate} aria-describedby={warnUnfiled ? areaHelpId : undefined}>
          {mutation.saving ? 'Creating…' : 'Create entry'}
        </button>
        <TransitionFeedback mutation={mutation} />
      </form>
    </details>
  )
}

function MaintenanceDriForm({ item, revision, viewerId, onChanged }) {
  const advisoryId = useId()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState(null)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState(null)
  const people = useLoadedPages(open ? '/assignees' : null, { project: item.project }, revision)
  const current = item.maintenance_dri
  const currentId = current?.id || ''
  const selection = draft ?? currentId
  const choices = (people.data?.items || []).filter(person => person.id && person.id !== currentId)
  const warnBeforeSave = viewerId && currentId && selection && currentId !== viewerId && selection !== currentId

  async function submit(event) {
    event.preventDefault()
    if (saving || selection === currentId) return
    setSaving(true)
    setNotice(null)
    try {
      const result = await request(`/knowledge/${encodeURIComponent(item.key)}/maintenance-dri`, {
        body: { dri: selection || null },
      })
      setDraft(null)
      setNotice({ text: 'Maintenance DRI updated.', advisory: result.assignment_advisory })
      onChanged()
    } catch (error) {
      setNotice({ error: true, text: error.message })
    } finally {
      setSaving(false)
    }
  }

  return (
    <details className="task-ownership knowledge-maintenance" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>Change maintenance DRI</summary>
      <form className="ownership-form" onSubmit={submit} data-reload-blocked={saving || selection !== currentId}>
        <label>Maintenance DRI
          <select value={selection} disabled={saving} onChange={event => {
            setDraft(event.target.value)
            setNotice(null)
          }}>
            <option value="">Unassigned</option>
            {current && <option value={currentId}>{current.name}</option>}
            {choices.map(person => <option key={person.id} value={person.id}>{person.name || person.username}</option>)}
          </select>
        </label>
        <ResourceStatus resource={people} label="eligible people" />
        <LoadMore page={people} label="eligible people" />
        {warnBeforeSave && <p id={advisoryId} role="note">
          This entry is maintained by someone else. Reassigning it changes its maintenance DRI.
        </p>}
        <button type="submit" disabled={saving || selection === currentId} aria-describedby={warnBeforeSave ? advisoryId : undefined}>
          {saving ? 'Saving…' : 'Save maintenance DRI'}
        </button>
        {notice && <div role={notice.error ? 'alert' : 'status'}>
          <p>{notice.text}</p>
          {notice.advisory && <p role="note">{notice.advisory}</p>}
        </div>}
      </form>
    </details>
  )
}

function KnowledgeSearch({ search, onSearch }) {
  const [draft, setDraft] = useState(search)
  return (
    <form className="knowledge-search" role="search" onSubmit={event => {
      event.preventDefault()
      onSearch(draft.trim())
    }}>
      <label>
        Search Knowledge
        <input type="search" value={draft} maxLength={160} onChange={event => setDraft(event.target.value)} />
      </label>
      <button type="submit">Search</button>
    </form>
  )
}

function DecisionSources({ sources = [], listHref, ticketLink = taskHref }) {
  if (!sources.length) return null
  return (
    <ul className="knowledge-sources" aria-label="Decision sources" role="list">
      {sources.map(source => source.entry ? (
        <li key={source.url || source.entry}><BoardLink href={entryHref(source.entry, listHref)}>{source.label}</BoardLink></li>
      ) : (
        <li key={source.event_id} data-decision-at={source.at}>
          <BoardLink href={ticketLink(source.task_key)}>{source.task_key}</BoardLink>
          <BoardLink href={eventHref(source.event_id)}>{source.label}</BoardLink>
        </li>
      ))}
    </ul>
  )
}

function AreaBranches({ areas, parent = '', entryLink, ticketLink, current }) {
  const children = areas.filter(area => area.path.split('/').slice(0, -1).join('/') === parent)
  if (!children.length) return null
  return (
    <ul>
      {children.map(area => (
        <li key={area.path}>
          <NavigationLink href={(area.available ? entryLink : ticketLink)(area.index)}
            aria-current={current === area.index ? 'page' : undefined}>
            <NavigationLabel>{area.path.split('/').at(-1)}</NavigationLabel>
          </NavigationLink>
          {!area.available && <span className="knowledge-stage-state">Index under review</span>}
          <AreaBranches areas={areas} parent={area.path} entryLink={entryLink} ticketLink={ticketLink} current={current} />
        </li>
      ))}
    </ul>
  )
}

function areaTree(areas) {
  const roots = new Map()
  for (const area of areas) {
    let children = roots
    let path = ''
    for (const name of area.path.split('/')) {
      path = path ? `${path}/${name}` : name
      if (!children.has(name)) children.set(name, { name, path, children: new Map() })
      const folder = children.get(name)
      if (path === area.path) folder.area = area
      children = folder.children
    }
  }
  return [...roots.values()]
}

function KnowledgeFolder({ name, count, active, children }) {
  const [open, setOpen] = useState(active)
  useEffect(() => {
    if (active) setOpen(true)
  }, [active])
  return (
    <li>
      <details className="knowledge-folder" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
        <summary>{name}{count != null && <span className="knowledge-folder-count"> ({count})</span>}</summary>
        {open && children}
      </details>
    </li>
  )
}

function FolderEntries({ project, path, index, order, revision, current, entryLink }) {
  const page = useLoadedPages('/knowledge', {
    project, area: path, unfiled: path ? undefined : 'true', order,
  }, revision, { limit: 100, loadAll: true })
  const entries = page.data?.items.filter(item => item.key !== index) || []
  const label = `entries in ${path || 'Unfiled'}`
  const emptyLabel = path ? `No ${page.data?.items.length ? 'other ' : ''}entries in this folder.` : 'No unfiled entries.'
  return (
    <>
      <ResourceStatus resource={page} label={label} />
      {entries.length > 0 && (
        <ul role="list" aria-label={label}>
          {entries.map(item => (
            <li key={item.id}>
              <NavigationLink className="knowledge-folder-link" href={entryLink(item.key)}
                aria-current={current === item.key ? 'page' : undefined}>
                <NavigationLabel><MarkdownInline text={item.title} links={false} /></NavigationLabel>
              </NavigationLink>
            </li>
          ))}
        </ul>
      )}
      {page.data && !page.error && page.data.next_cursor == null && entries.length === 0 && (
        <p className="knowledge-folder-empty">{emptyLabel}</p>
      )}
    </>
  )
}

function countFolder(folder, counts) {
  let count = counts.get(folder.path) || 0
  for (const child of folder.children.values()) count += countFolder(child, counts)
  folder.count = count
  return count
}

function AreaFolder({ folder, project, selected, order, revision, entryLink, ticketLink, current }) {
  const { name, path, area, children } = folder
  const active = Boolean(current && current === area?.index ||
    selected?.project === project && (selected.area === path || selected.area?.startsWith(path + '/')))
  return (
    <KnowledgeFolder name={name} count={folder.count} active={active}>
      {children.size > 0 && (
        <ul role="list">
          {[...children.values()].map(child => (
            <AreaFolder key={child.path} folder={child} project={project} selected={selected} order={order}
              revision={revision} entryLink={entryLink} ticketLink={ticketLink} current={current} />
          ))}
        </ul>
      )}
      {area && <div className="knowledge-folder-index">
        {area.index ? (
          <NavigationLink className="knowledge-folder-link" href={(area.available ? entryLink : ticketLink)(area.index)}
            aria-current={current === area.index ? 'page' : undefined}>
            <NavigationLabel>{area.available ? <>Index · <MarkdownInline text={area.title || name} links={false} /></>
              : 'Index under review'}</NavigationLabel>
          </NavigationLink>
        ) : <span className="knowledge-stage-state">Index unavailable</span>}
      </div>}
      <FolderEntries project={project} path={path} index={area?.index} order={order} revision={revision}
        current={current} entryLink={entryLink} />
    </KnowledgeFolder>
  )
}

function KnowledgeDirectory({ directory, projects, entryLink, ticketLink, current, selected, signed, project, order, revision }) {
  const projectTitles = new Map(projects?.map(({ prefix, title }) => [prefix, title]))
  const projectAreas = new Map()
  const indexes = directory.data?.areas || []
  const unavailable = signed ? directory.data?.unavailable_areas || [] : []
  for (const area of [...indexes, ...unavailable]) {
    const areas = projectAreas.get(area.project) || []
    areas.push(area)
    projectAreas.set(area.project, areas)
  }
  const entryCounts = directory.data?.entry_counts
  const projectCounts = new Map()
  let unfiled = 0
  for (const { project: prefix, path, count } of entryCounts || []) {
    if (path == null) {
      unfiled += count
      continue
    }
    if (!projectCounts.has(prefix)) projectCounts.set(prefix, new Map())
    projectCounts.get(prefix).set(path, count)
  }
  return (
    <>
      <ResourceStatus resource={directory} label="areas" />
      {(signed || projectAreas.size > 0) && (
        <nav className={`panel knowledge-directory${signed ? ' knowledge-directory-folders' : ''}`} aria-label="Knowledge areas">
          <h2>{signed ? 'Browse by area' : 'Areas'}</h2>
          {[...projectAreas].map(([prefix, areas]) => {
            const title = projectTitles.get(prefix) || prefix
            const folders = signed ? areaTree(areas) : []
            if (signed && entryCounts) {
              const counts = projectCounts.get(prefix) || new Map()
              for (const folder of folders) countFolder(folder, counts)
            }
            return (
              <section key={prefix} aria-label={title}>
                <h3>{title}</h3>
                {signed ? <ul role="list">
                  {folders.map(folder => (
                    <AreaFolder key={folder.path} folder={folder} project={prefix} selected={selected} order={order}
                      revision={revision} entryLink={entryLink} ticketLink={ticketLink} current={current} />
                  ))}
                </ul> : <AreaBranches areas={areas} entryLink={entryLink} ticketLink={ticketLink} current={current} />}
              </section>
            )
          })}
          {signed && <ul role="list">
            <KnowledgeFolder key={project || 'all'} name="Unfiled" count={entryCounts ? unfiled : undefined}
              active={Boolean(selected && !selected.area && (!project || selected.project === project))}>
              <FolderEntries project={project} order={order} revision={revision} current={current} entryLink={entryLink} />
            </KnowledgeFolder>
          </ul>}
        </nav>
      )}
    </>
  )
}

export function StageKnowledgeForm({ ticket, sourceEvent, onChanged }) {
  const [entry, setEntry] = useState('')
  const [brief, setBrief] = useState('')
  const [receipt, setReceipt] = useState('')
  const mutation = useTransitionRequest(result => {
    setReceipt(result.receipt)
    setEntry('')
    setBrief('')
    onChanged()
  })
  const ready = entry.trim() && brief.trim()

  function submit(event) {
    event.preventDefault()
    if (!ready || mutation.blocked) return
    setReceipt('')
    return mutation.submit(`/tasks/${encodeURIComponent(ticket)}/knowledge-stage`, {
      entry: entry.trim(), brief: brief.trim(), source_event: sourceEvent,
    })
  }

  return (
    <details className="task-ownership">
      <summary>Stage for knowledge</summary>
      <form className="ownership-form" onSubmit={submit}
        data-reload-blocked={Boolean(mutation.blocked || entry || brief)}>
        <label>Knowledge entry key
          <input type="text" placeholder="T-123" maxLength={28} value={entry} required disabled={mutation.blocked}
            onChange={event => { setEntry(event.target.value); mutation.clear() }} />
        </label>
        <label>Proposed replacement brief
          <textarea rows={3} value={brief} required disabled={mutation.blocked}
            onChange={event => { setBrief(event.target.value); mutation.clear() }} />
        </label>
        <button type="submit" disabled={!ready || mutation.blocked}>
          {mutation.saving ? 'Staging…' : 'Stage change'}
        </button>
        {receipt && <p role="status">{receipt}</p>}
        <TransitionFeedback mutation={mutation} />
      </form>
    </details>
  )
}

export function StagedWork({ changes, ticketLink = taskHref, onWithdraw, withdrawing, canApply, revision, onChanged }) {
  return changes?.length > 0 && (
    <section className="knowledge-stages" aria-label="Staged work">
      <h3>Staged work</h3>
      <ul className="context-list" role="list">
        {changes.map(change => (
          <li key={`${change.entry}:${change.source}:${change.review_event_id ?? 'legacy'}`}
            data-staged-at={change.staged_at} data-source-at={change.source_at}>
            <BoardLink href={ticketLink(change.source)}>{change.source}</BoardLink> <MarkdownInline text={change.source_title} links={false} />
            <span className="knowledge-stage-state">
              {change.acknowledged_event_id ? <BoardLink href={eventHref(change.acknowledged_event_id)}>Already covered</BoardLink>
                : change.applied_event_id ? <BoardLink href={eventHref(change.applied_event_id)}>Applied</BoardLink>
                : change.conflict ? change.conflict : 'Staged'}
            </span>
            <span className="knowledge-stage-actions">
              {change.review_event_id &&
                <BoardLink href={eventHref(change.review_event_id)}>Review #{change.review_event_id}</BoardLink>}
              {change.source_event_id && change.source_event_id !== change.review_event_id &&
                <BoardLink href={eventHref(change.source_event_id)}>Source event</BoardLink>}
              {onWithdraw && pendingProposal(change) &&
                <button type="button" onClick={() => onWithdraw(change.staged_event_id)} disabled={withdrawing}
                  aria-label={`Withdraw proposal from ${change.source}${change.review_event_id ? `, Review ${change.review_event_id}` : ''}`}>
                  Withdraw proposal
                </button>}
            </span>
            {canApply && pendingProposal(change) && <KnowledgeStageApply change={change}
              revision={revision} onChanged={onChanged} />}
          </li>
        ))}
      </ul>
    </section>
  )
}

function pendingProposal(change) {
  return change.staged_event_id && !change.applied_event_id && !change.acknowledged_event_id
}

function KnowledgeTicket({ ticket, revision }) {
  const resource = useResource(ticket ? '/tasks/' + encodeURIComponent(ticket) : null, revision)
  const record = resource.data
  const task = record?.task
  useContentTitle(task?.title ? `${task.key} · ${task.title}` : null)
  return (
    <>
      <ResourceStatus resource={resource} label="ticket details" />
      {task && <>
        <h2><MarkdownInline text={task.title} links={false} /></h2>
        <p className="knowledge-ticket-meta">
          <span className="ticket-id">{task.key}</span>
          <Status state={task.display_state || task.state} />
          <BoardLink href={taskHref(task.key)}>Open full ticket</BoardLink>
        </p>
        {record.brief && <Markdown text={record.brief} relatedTasks={record.related_tasks} />}
        {task.note && <section aria-label={task.summary_label || 'Latest update'}>
          <h3>{task.summary_label || 'Latest update'}</h3>
          <Markdown text={task.note} relatedTasks={record.related_tasks} />
        </section>}
      </>}
    </>
  )
}

function KnowledgeEntry({ item, currentHref, listHref, entryLink, ticketLink, verified, revision, viewerId,
  preview, onChanged, record, RecordTools, areaOrder, onAreaOrder, creationAdvisory, viewButton, onOpenView }) {
  const [editing, setEditing] = useState(false)
  const [savingArchive, setSavingArchive] = useState(false)
  const [archiveError, setArchiveError] = useState(null)
  const withdrawal = useTransitionRequest(() => onChanged(), 'Knowledge proposal withdrawn.')
  const canChangeArchive = verified && !preview && item.can_set_archive
  const showArchiveAction = canChangeArchive && (item.archived || editing)
  const canAssignMaintainer = verified && !preview && !item.archived && item.can_assign_maintenance_dri
  const areaIndex = Array.isArray(item.area_entries)
  const canPlace = verified && !preview && !item.archived && item.can_place && !areaIndex
  const canLogActivity = verified && !preview && !item.archived && item.can_add_activity
  const canEditDetails = verified && !preview && !item.archived
    && record.data?.task?.record_kind === 'knowledge' && record.data.can_edit_details
  const hasPendingProposal = item.staged_work?.some(pendingProposal)
  const canApply = verified && !preview && !item.archived && item.can_apply_stage && hasPendingProposal
  const canWithdraw = verified && !preview && !item.archived && item.can_withdraw_stage
    && item.stage_entry_revision && hasPendingProposal
  const withdraw = stagedEvent => withdrawal.submit(`/tasks/${encodeURIComponent(item.key)}/knowledge-stages/${stagedEvent}/withdraw`, {
    entry_revision: item.stage_entry_revision,
  })
  const maintainer = item.maintenance_dri
  const supporting = <KnowledgeSupportingDetails data={record.data?.knowledge_support} item={item}
    listHref={listHref} entryLink={entryLink} ticketLink={ticketLink} />

  async function changeArchive() {
    setArchiveError(null)
    setSavingArchive(true)
    try {
      await request(`/knowledge/${encodeURIComponent(item.key)}/archive`, {
        method: 'PUT', body: { archived: !item.archived, expected_revision: item.archive_revision },
      })
      setEditing(false)
      onChanged()
    } catch (error) {
      setArchiveError(error.message)
    } finally {
      setSavingArchive(false)
    }
  }

  return <>
    <div className="knowledge-entry-heading">
      <h2><MarkdownInline text={item.title} links={false} /></h2>
      {onOpenView && <button type="button" className="knowledge-view-button" ref={viewButton}
        aria-haspopup="dialog" onClick={onOpenView}>Open full screen</button>}
      {(canEditDetails || canAssignMaintainer || canPlace || canLogActivity || canApply || canWithdraw || (canChangeArchive && !item.archived)) &&
        <EditToggle label="Edit knowledge entry" active={editing} onToggle={() => setEditing(value => !value)} />}
    </div>
    <p className="knowledge-ticket-meta">
      {verified ? <NavigationLink className="ticket-id" href={ticketLink(item.key)}><NavigationLabel>{item.key}</NavigationLabel></NavigationLink>
        : <span className="ticket-id">{item.key}</span>}
      {verified && currentHref && <NavigationLink className="history-link" href={historyHref(currentHref)}>
        <NavigationLabel>History</NavigationLabel>
      </NavigationLink>}
    </p>
    {(item.archived || showArchiveAction) && <div className="knowledge-ticket-meta">
      {item.archived && <span>Archived</span>}
      {showArchiveAction && <button type="button" disabled={savingArchive} onClick={changeArchive}>
        {item.archived ? 'Unarchive' : 'Archive'}
      </button>}
    </div>}
    {archiveError && <p role="alert">{archiveError}</p>}
    {item.area && <p className="knowledge-area-label">{areaIndex ? 'Area index · ' : ''}{item.area}</p>}
    {verified && maintainer !== undefined && <p className="knowledge-area-label">
      Maintenance DRI <strong>
        {maintainer?.name && <AssigneeAvatar name={maintainer.name} url={maintainer.avatar_url} />}
        {maintainer?.name || 'Unassigned'}
      </strong>
    </p>}
    {editing && canAssignMaintainer && <MaintenanceDriForm item={item} revision={revision} viewerId={viewerId} onChanged={onChanged} />}
    {!item.area && creationAdvisory && <p role="status">
      {creationAdvisory}{canPlace && !editing && <> Open <strong>Edit knowledge entry</strong> to find it.</>}
    </p>}
    {editing && canPlace && <KnowledgePlacement item={item} onChanged={onChanged} />}
    <KnowledgeReading item={item} />
    {verified && <StagedWork changes={item.staged_work} ticketLink={ticketLink}
      onWithdraw={editing && canWithdraw ? withdraw : undefined} withdrawing={withdrawal.blocked}
      canApply={editing && canApply} revision={revision} onChanged={onChanged} />}
    <TransitionFeedback mutation={withdrawal} />
    <KnowledgeAreaEntries item={item} areaOrder={areaOrder} onAreaOrder={onAreaOrder} entryLink={entryLink} />
    {verified && !preview && <KnowledgeRelationships entry={item.key} revision={revision} />}
    {verified && RecordTools ? <RecordTools id={item.key} detail={record} revision={revision}
      canEditDetails={canEditDetails} canLogActivity={canLogActivity} editing={editing} onChanged={onChanged}>
      {supporting}
    </RecordTools> : supporting}
  </>
}

function KnowledgeReading({ item }) {
  return <>
    {item.summary && <Markdown text={item.summary} />}
    <PublicKnowledgeAttachments attachments={item.attachments} label="Knowledge attachments" />
  </>
}

function KnowledgeSupportingDetails({ data, item, listHref, entryLink, ticketLink }) {
  const heading = useId()
  if (!data) return <DecisionSources sources={item.sources} listHref={listHref} ticketLink={ticketLink} />
  if (!data.related.length && !data.sources.length) return null
  return <section className="ticket-context-content knowledge-support" aria-labelledby={heading}>
    <h3 id={heading}>Supporting details</h3>
    {[['ticket', 'Related tickets', ticketLink], ['knowledge', 'Related Knowledge entries', entryLink]].map(([type, label, href]) => {
      const links = data.related.filter(link => link.type === type)
      return links.length > 0 && <div key={type}>
        <h4>{label}</h4>
        <ul className="context-list" aria-label={label}>
          {links.map(link => <li key={link.id}>
            <NavigationLink href={href(link.id)}>
              <span className="ticket-id">{link.id}</span>{' '}
              <MarkdownInline text={link.title} links={false} />
            </NavigationLink>
          </li>)}
        </ul>
      </div>
    })}
    {data.sources.length > 0 && <div>
      <h4>Sources</h4>
      <EvidenceLinks links={data.sources} label="Sources" ticketSources />
    </div>}
  </section>
}

function KnowledgeAreaEntries({ item, areaOrder, onAreaOrder, entryLink }) {
  const heading = useId()
  if (!item.area_entries?.length) return null
  return (
      <section className="knowledge-area-entries">
        <div className="knowledge-area-heading">
          <h3 id={heading}>Entries in this area</h3>
          {onAreaOrder && <label className="knowledge-order">
            Sort area entries
            <select value={areaOrder} onChange={event => onAreaOrder(event.currentTarget.value)}>
              <option value="">Title</option>
              <option value="newest">Newest update</option>
              <option value="oldest">Oldest update</option>
            </select>
          </label>}
        </div>
        <ul className="context-list" aria-labelledby={heading} role="list">
          {sortedAreaEntries(item.area_entries, areaOrder).map(note => (
            <li key={note.key}>
              <NavigationLink href={entryLink(note.key)}>
                <NavigationLabel><MarkdownInline text={note.title} links={false} /></NavigationLabel>
              </NavigationLink>
              {note.updated_at && <div className="last-activity">Last updated <Timestamp at={note.updated_at} /></div>}
            </li>
          ))}
        </ul>
      </section>
  )
}

const fullViewModes = [{ value: 'entry', label: 'Entry' }, { value: 'graph', label: 'Graph' }]

function saveKnowledgeView(changes) {
  const state = window.history.state
  window.history.replaceState({ ...state, knowledgeView: { ...state?.knowledgeView, ...changes } }, '')
}

function KnowledgeFullView({ item, currentHref, listHref, entryLink, ticketLink, verified, revision, areaOrder, support, onClose }) {
  const dialog = useRef(null)
  const back = useRef(null)
  const heading = useId()
  const [view, setView] = useState(() => window.history.state?.knowledgeView ?? {})
  const mode = verified && view.mode === 'graph' ? 'graph' : 'entry'
  useLayoutEffect(() => {
    dialog.current.showModal()
    back.current.focus({ preventScroll: true })
  }, [])

  function changeMode(next) {
    const selection = { mode: next, link: null }
    saveKnowledgeView(selection)
    setView(selection)
    dialog.current.scrollTop = 0
  }

  function rememberGraphLink(event, cursors) {
    if (event.defaultPrevented || event.button !== 0
      || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    const link = event.currentTarget
    saveKnowledgeView({ link: {
      node: link.dataset.graphNode,
      cursors,
      dialogScroll: dialog.current.scrollTop,
      listScroll: link.closest('ul').scrollTop,
    } })
  }

  return <dialog className="knowledge-full-view" ref={dialog} aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); onClose() }}>
    <header className="knowledge-full-heading">
      <div>
        <h2 id={heading}><MarkdownInline text={item.title} links={false} /></h2>
        <p className="knowledge-ticket-meta">
          {verified ? <>
            <NavigationLink className="ticket-id" href={ticketLink(item.key)}>{item.key}</NavigationLink>
            <NavigationLink className="history-link" href={historyHref(currentHref)}>History</NavigationLink>
          </> : <span className="ticket-id">{item.key}</span>}
          {item.area && <span className="knowledge-area-label">{item.area}</span>}
          {item.archived && <span>Archived</span>}
        </p>
      </div>
      <button type="button" ref={back} onClick={onClose}>Back to entry</button>
    </header>
    {verified && <div className="knowledge-full-tabs">
      <SegmentedControl label="Entry view" value={mode} options={fullViewModes} onChange={changeMode} />
    </div>}
    {mode === 'graph' ? <KnowledgeRelationships entry={item.key} revision={revision} fullView
      onNavigate={rememberGraphLink} restoreLink={view.link} />
      : <article className="knowledge-full-reading">
        <KnowledgeReading item={item} />
        <KnowledgeAreaEntries item={item} areaOrder={areaOrder} entryLink={entryLink} />
        <KnowledgeSupportingDetails data={support} item={item} listHref={listHref}
          entryLink={entryLink} ticketLink={ticketLink} />
      </article>}
  </dialog>
}

function sortedAreaEntries(entries, order) {
  if (!order) return entries
  return [...entries].sort((left, right) => {
    const leftTime = Date.parse(left.updated_at)
    const rightTime = Date.parse(right.updated_at)
    const leftDated = Number.isFinite(leftTime)
    const rightDated = Number.isFinite(rightTime)
    const difference = order === 'oldest' ? leftTime - rightTime : rightTime - leftTime
    return Number(rightDated) - Number(leftDated) || difference || left.key.localeCompare(right.key, 'en', { numeric: true })
  })
}

function KnowledgeDetail({ item, entry, ticket, listHref, entryLink, ticketLink, detail, history, verified, areaOrder, onAreaOrder,
  revision, preview, viewerId, onChanged, RecordTools, creationAdvisory, fullView, onFullViewChange }) {
  const currentHref = entry && entryLink(entry)
  const record = useResource(verified && RecordTools && item && !history
    ? queryPath(`/tasks/${encodeURIComponent(item.key)}`, { knowledge_support: 'true' }) : null, revision)
  const viewButton = useRef(null)
  const returnPosition = useRef(null)

  useLayoutEffect(() => {
    if (fullView) {
      const saved = window.history.state?.knowledgeView?.opener
      if (saved?.entry === entry) returnPosition.current = saved
      else if (returnPosition.current?.entry === entry) saveKnowledgeView({ opener: returnPosition.current })
      return
    }
    if (!returnPosition.current) return
    if (returnPosition.current.entry !== entry) {
      returnPosition.current = null
      return
    }
    const { left, top } = returnPosition.current
    returnPosition.current = null
    const frame = window.requestAnimationFrame(() => {
      viewButton.current?.focus({ preventScroll: top !== undefined })
      if (top !== undefined) window.scrollTo(left, top)
    })
    return () => window.cancelAnimationFrame(frame)
  }, [entry, fullView])

  function openView() {
    returnPosition.current = { entry, left: window.scrollX, top: window.scrollY }
    onFullViewChange(true)
  }

  function closeView() {
    if (returnPosition.current?.entry === entry) {
      window.history.back()
    } else {
      returnPosition.current = { entry }
      onFullViewChange(false, true)
    }
  }

  return (
    <section className="knowledge-detail" id="knowledge-detail" tabIndex={-1} aria-label="Selected knowledge detail">
      <BackLink className="knowledge-back" href={listHref}>Back to Knowledge</BackLink>
      {ticket ? <KnowledgeTicket ticket={verified ? ticket : null} revision={revision} /> : <>
        <ResourceStatus resource={detail} label="knowledge entry" />
        {detail.data?.items.length === 0 && <p className="section-message">No matching entries.</p>}
        {item && (history && verified
          ? <RecordHistory record={entry} currentHref={currentHref} history={history} revision={revision} knowledge />
          : <KnowledgeEntry key={item.key} item={item} currentHref={currentHref} listHref={listHref} entryLink={entryLink}
            ticketLink={ticketLink} verified={verified} revision={revision} preview={preview} viewerId={viewerId}
            onChanged={onChanged} record={record} RecordTools={RecordTools} areaOrder={areaOrder} onAreaOrder={onAreaOrder}
            creationAdvisory={creationAdvisory} viewButton={viewButton} onOpenView={onFullViewChange ? openView : undefined} />)}
        {item && fullView && !history && onFullViewChange && <KnowledgeFullView item={item} currentHref={currentHref}
          listHref={listHref} entryLink={entryLink} ticketLink={ticketLink} verified={verified} revision={revision}
          areaOrder={areaOrder} support={record.data?.knowledge_support} onClose={closeView} />}
      </>}
    </section>
  )
}

export default function Knowledge({ session, verified, publicRead, revision, projects, search, entry, ticket, history,
  preview, project, order = '', areaOrder = '', onSearch, onOrder, onAreaOrder, onChanged, RecordTools,
  fullView, onFullViewChange }) {
  const [editing, setEditing] = useState(false)
  const [creationReceipt, setCreationReceipt] = useState(null)
  const readable = verified || publicRead
  const page = useLoadedPages(readable ? '/knowledge' : null, {
    q: search, project, order: order || undefined,
  }, revision)
  const detail = useLoadedPages(readable && entry ? '/knowledge' : null, { entry }, revision)
  const item = detail.data?.items[0]
  const signedTree = verified && !preview
  const directory = useResource(readable && !search
    ? queryPath('/knowledge/areas', { project, tree: signedTree || undefined }) : null, revision)
  const listHref = knowledgeListHref(search, { order, project })
  const entryLink = key => entryHref(key, listHref)
  const ticketLink = verified ? key => knowledgeRecordHref(listHref, 'ticket', key) : taskHref
  const selectedTicket = !entry && ticket
  const selected = entry || selectedTicket
  const showDetail = readable && (entry || (verified && /^[A-Z][A-Z0-9]{0,7}-[1-9]\d*$/i.test(selectedTicket || '')))
  const fragment = entry ? entryLink(entry) : selectedTicket ? knowledgeRecordHref(listHref, 'ticket', selectedTicket) : listHref
  const login = useSignInHref(history && entry ? historyHref(fragment, history) : fragment)
  const signIn = session.data?.sign_in_available || session.error?.status === 401
  const writableProjects = projects?.filter(project => project.can_create_knowledge === true) || []
  const proposalProjects = projects?.filter(item => item.can_reconcile_knowledge === true
    && (!project || project === item.prefix)) || []
  const editControls = verified && !preview && (writableProjects.length > 0 || proposalProjects.length > 0)
  useContentTitle(readable && item ? `${entry} · ${item.title}` : null)

  return (
    <section className={`knowledge${showDetail ? ' has-detail' : ''}`} aria-labelledby="knowledge">
      <div className="page-heading">
        <h1 id="knowledge" tabIndex={-1}>Brain</h1>
        {signedTree && <GlobalKnowledgeGraph key={project || 'all'} project={project} projects={projects} revision={revision} />}
      </div>
      {readable ? <div className="knowledge-layout">
        <aside className="knowledge-browser" aria-label="Knowledge navigation">
          <div className="knowledge-browse-controls">
            <KnowledgeSearch key={search} search={search} onSearch={onSearch} />
            {!preview && onOrder && <label className="knowledge-order">
              Sort by
              <select value={order} onChange={event => onOrder(event.currentTarget.value)}>
                <option value="">Default order</option>
                <option value="updated">Last updated</option>
              </select>
            </label>}
            {editControls &&
              <EditToggle label="Edit Knowledge" active={editing} onToggle={() => setEditing(value => !value)} />}
          </div>
          {editControls && <div hidden={!editing}>
            {writableProjects.length > 0 && <KnowledgeCreate projects={writableProjects} active={editing}
              revision={revision} onCreated={(id, advisory) => {
                setCreationReceipt(advisory ? { id, advisory } : null)
                onChanged()
              }} />}
            {proposalProjects.length > 0 && <KnowledgeReconciliation key={project || 'all'} projects={proposalProjects}
              entryLink={entryLink} onChanged={onChanged} />}
          </div>}
          {!search && <KnowledgeDirectory directory={directory} projects={projects} entryLink={entryLink}
            ticketLink={ticketLink} current={selected} selected={item} signed={signedTree}
            project={project} order={order} revision={revision} />}
          <ResourceStatus resource={page} label="knowledge entries" />
          {page.data?.items.length === 0 && <p className="section-message">
            {search ? 'No matching entries.' : 'No knowledge entries yet.'}
          </p>}
          {page.data?.items.length > 0 && (
            <ol className="knowledge-list" aria-label="Knowledge entries" role="list">
              {page.data.items.map(entry => (
                <li className="panel" key={entry.id}>
                  <h2><NavigationLink href={entryLink(entry.key)} aria-current={!selectedTicket && selected === entry.key ? 'page' : undefined}>
                    <NavigationLabel><MarkdownInline text={entry.title} links={false} /></NavigationLabel>
                  </NavigationLink></h2>
                  {verified ? <NavigationLink className="ticket-id" href={ticketLink(entry.key)}
                    aria-current={selectedTicket === entry.key ? 'page' : undefined}><NavigationLabel>{entry.key}</NavigationLabel></NavigationLink>
                    : <span className="ticket-id">{entry.key}</span>}
                  {verified && entry.last_activity && <p className="last-activity knowledge-last-activity">
                    Last activity {entry.last_activity.label && <span>· {entry.last_activity.label} </span>}
                    <BoardLink href={eventHref(entry.last_activity.id)}><ReportTime at={entry.last_activity.at} linked /></BoardLink>
                  </p>}
                  {entry.area && <p className="knowledge-area-label">{entry.area}</p>}
                  {verified && entry.maintenance_dri !== undefined && <p className="knowledge-area-label">
                    Maintenance DRI <strong>{entry.maintenance_dri?.name || 'Unassigned'}</strong>
                  </p>}
                  <div className="knowledge-list-context">
                    {entry.summary && <Markdown text={entry.summary} />}
                    <DecisionSources sources={entry.sources} listHref={listHref} ticketLink={ticketLink} />
                    {verified && <StagedWork changes={entry.staged_work} ticketLink={ticketLink} />}
                  </div>
                </li>
              ))}
            </ol>
          )}
          <LoadMore page={page} label="Knowledge entries" />
        </aside>
        {showDetail ? <KnowledgeDetail key={selected} item={item} entry={entry} ticket={selectedTicket} listHref={listHref}
          entryLink={entryLink} ticketLink={ticketLink} detail={detail} history={history} verified={verified}
          revision={revision} preview={preview} viewerId={session.data?.actor?.id} onChanged={onChanged} RecordTools={RecordTools}
          areaOrder={areaOrder} onAreaOrder={onAreaOrder}
          fullView={fullView} onFullViewChange={!preview ? onFullViewChange : undefined}
          creationAdvisory={creationReceipt?.id === entry ? creationReceipt.advisory : null} />
          : <p className="knowledge-selection" id={selected ? 'knowledge-detail' : undefined} tabIndex={selected ? -1 : undefined}>
            {selected ? 'Ticket unavailable.' : 'Select an entry to read it here.'}
          </p>}
      </div> : <div id={selected ? 'knowledge-detail' : undefined} tabIndex={selected ? -1 : undefined}>
        {signIn ? <a href={login}>Sign in to view Knowledge</a> : <ResourceStatus resource={session} label="your session" />}
      </div>}
    </section>
  )
}

export function TicketKnowledgeLinks({ ticket, revision }) {
  const page = useLoadedPages('/knowledge', { source: ticket }, revision)
  if (!page.data?.items.length && !page.error) return null
  return (
    <section className="ticket-knowledge" aria-label="Knowledge entries">
      <h2>Knowledge</h2>
      <ResourceStatus resource={page} label="linked decisions" />
      <ul className="context-list" role="list">
        {page.data?.items.map(item => {
          const stage = item.staged_work?.find(change => change.source === ticket)
          return (
            <li key={item.id}>
              <BoardLink href={entryHref(item.key)}><MarkdownInline text={item.title} links={false} /></BoardLink>
              {stage && <span className="knowledge-stage-state">
                {stage.acknowledged_event_id ? 'Already covered' : stage.applied_event_id ? 'Applied'
                  : stage.conflict ? 'Needs review' : 'Staged work'}
              </span>}
            </li>
          )
        })}
      </ul>
      <LoadMore page={page} label="linked decisions" />
    </section>
  )
}
