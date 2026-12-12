import React, { lazy, Suspense, useEffect, useId, useRef, useState } from 'react'
import { BoardLink, NavigationLabel, NavigationLink } from './BoardNavigation.jsx'
import { useLoadedPages, useResource } from './data.js'
import { entryHref } from './Knowledge.jsx'
import { MarkdownInline } from './Markdown.jsx'
import { goalsHref, goalTicketHref } from './projectScope.js'
import { LoadMore, ResourceStatus, taskHref } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'
import { manualKinds, relationshipLabels } from './relationshipKinds.js'
import './recordGraph.css'

const GraphStage = lazy(() => import('./KnowledgeGraph.jsx').then(module => ({ default: module.GraphStage })))

export function recordGraphHref(href) {
  const [anchor, query] = href.split('?', 2)
  const params = new URLSearchParams(query)
  params.set('graph', 'true')
  params.set('section', 'record-graph')
  return `${anchor}?${params}`
}

function RecordLink({ node }) {
  return <BoardLink className="record-relationship-link" href={node.url}>
    <span className="ticket-id">{node.key}</span>{' '}
    <MarkdownInline text={node.title || node.key} links={false} />
  </BoardLink>
}

function RelationshipEditor({ path, draft, onClose, onChanged }) {
  const heading = useId()
  const dialog = useRef(null)
  const [kind, setKind] = useState(draft.relationship?.kind || 'related_to')
  const [target, setTarget] = useState(draft.relationship?.target.key || '')
  const [removing, setRemoving] = useState(false)
  const { relationship, origin } = draft
  const title = origin ? 'Create follow-up' : removing ? 'Remove relationship' : relationship ? 'Edit relationship' : 'Add relationship'
  const mutation = useTransitionRequest(result => {
    onChanged(result)
    dialog.current?.close()
  })
  useEffect(() => { dialog.current?.showModal() }, [])
  function save(event) {
    event.preventDefault()
    if (origin) {
      const fields = new FormData(event.currentTarget)
      mutation.submit('/tasks', {
        project: origin.split('-')[0], origin_ticket: origin,
        title: fields.get('title').trim(), step: fields.get('step').trim(),
        ...(fields.get('brief').trim() && { brief: fields.get('brief').trim() }),
      })
      return
    }
    if (removing) {
      mutation.submit(path + '/remove', { relationship_id: relationship.id })
      return
    }
    const targetId = target.trim().toUpperCase()
    if (!targetId) return
    mutation.submit(path, {
      kind,
      ...(relationship && { relationship_id: relationship.id }),
      ...((!relationship || targetId !== relationship.target.key) && { target_id: targetId }),
    })
  }
  return <dialog ref={dialog} className="record-relationship-editor" aria-labelledby={heading} onClose={onClose}
    onCancel={event => { if (mutation.saving) event.preventDefault() }}>
    <form onSubmit={save} data-reload-blocked="true">
      <h2 id={heading}>{title}</h2>
      {origin ? <>
        <p>The new ticket will link back to {origin} as its origin.</p>
        <label>Title<input name="title" required disabled={mutation.blocked} /></label>
        <label>Next step<input name="step" required disabled={mutation.blocked} /></label>
        <label>Description (optional)<textarea name="brief" rows={3} disabled={mutation.blocked} /></label>
      </> : removing ? <p>Remove the link to {relationship.target.key}? Both records will stay in place.</p> : <>
        <label>Relationship
          <select value={kind} onChange={event => setKind(event.target.value)} disabled={mutation.blocked}>
            {Object.entries(manualKinds).map(([value, [label]]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        {kind === 'depends_on' && <p>This link does not put the ticket into Waiting.</p>}
        <label>{kind === 'originated_from' ? 'Origin ticket key' : 'Target record key'}
          <input value={target} onChange={event => setTarget(event.target.value)} spellCheck={false}
            autoCapitalize="characters" placeholder={kind === 'originated_from' ? 'T-123' : 'T-123 or G-456'}
            required disabled={mutation.blocked} />
        </label>
      </>}
      <div className="record-relationship-editor-actions">
        <button type="submit" disabled={mutation.blocked || (!origin && !removing && !target.trim())}>
          {mutation.saving ? 'Saving…' : origin || removing ? title : 'Save relationship'}
        </button>
        {relationship && !removing && <button type="button" disabled={mutation.blocked}
          onClick={() => setRemoving(true)}>Remove link</button>}
        <button type="button" disabled={mutation.saving} onClick={() => dialog.current?.close()}>Cancel</button>
      </div>
      <TransitionFeedback mutation={mutation} />
    </form>
  </dialog>
}

export function recordRelationshipRows(record) {
  return [...(record?.relationships || []), ...(record?.peer_relationships || [])].map(relationship => {
    const { direction, kind, target } = relationship
    const incoming = direction === 'incoming'
    const [forward, reverse] = relationshipLabels[kind] || manualKinds.related_to
    return {
      label: incoming ? reverse : forward, reverseLabel: incoming ? forward : reverse,
      incoming, directed: forward !== reverse, node: { ...target, type: target.record_kind },
      relationship: kind === 'peer_request' ? undefined : relationship,
    }
  })
}

export function DetailRelationships(props) {
  if (!props.graphHref && !props.relationships.length) return null
  return <RecordRelationships {...props} />
}

function RecordRelationships({ relationships, initialLimit = Infinity, ready = true, graphHref, editor, renderActions, children }) {
  const heading = useId()
  const [draft, setDraft] = useState(null)
  const [created, setCreated] = useState(null)
  const add = useRef(null)
  const firstExtra = useRef(null)
  const [expanded, setExpanded] = useState(false)
  const limited = !expanded && relationships.length > initialLimit
  const rows = limited ? relationships.slice(0, initialLimit) : relationships
  useEffect(() => {
    if (expanded) firstExtra.current?.querySelector('a')?.focus()
  }, [expanded])
  function closeEditor() {
    const opener = draft?.opener
    setDraft(null)
    if (opener?.isConnected) opener.focus()
    else add.current?.focus()
  }
  const actionsVisible = Boolean(editor)
  return <section className="record-relationships" aria-labelledby={heading}>
    <header>
      <h2 id={heading}>Relationships</h2>
      <div className="record-relationship-heading-actions">
        {graphHref && <NavigationLink id="record-relationships" className="record-graph-open"
          href={graphHref}><NavigationLabel>Open graph</NavigationLabel></NavigationLink>}
        {actionsVisible && editor.canAdd && <button ref={add} type="button"
          onClick={event => setDraft({ opener: event.currentTarget })}>Add relationship</button>}
        {editor?.origin && <button type="button"
          onClick={event => setDraft({ opener: event.currentTarget, origin: editor.origin })}>Create follow-up</button>}
      </div>
    </header>
    {created && <p role="status">Created follow-up <BoardLink href={taskHref(created)}>{created}</BoardLink></p>}
    {relationships.length > 0 ? <ul className="record-relationship-list" aria-label="Relationship list" role="list">
      {rows.map((relation, index) => {
        const { label, node, step, status, details, relationship } = relation
        return <li ref={index === initialLimit ? firstExtra : undefined} key={relationship?.id ?? JSON.stringify([label, node.key, step?.position])}>
          <span className="record-relationship-label">{label}</span>{' '}
          <RecordLink node={node} />
          {step && <span className="record-relationship-status">{' · '}Step {step.position}. {step.label}</span>}
          {status && <span className="record-relationship-status">{' · '}{status}</span>}
          {details && <div className="record-relationship-details">{details}</div>}
          {(actionsVisible || renderActions) && <div className="record-relationship-actions">
            {actionsVisible && relationship?.direction === 'outgoing' && relationship.can_edit && <button type="button"
              aria-label={`Edit relationship with ${node.key}`}
              onClick={event => setDraft({ opener: event.currentTarget, relationship })}>Edit</button>}
            {renderActions?.(relation)}
          </div>}
        </li>
      })}
    </ul> : ready && <p className="section-message">No visible relationships.</p>}
    {limited && <button type="button" onClick={() => setExpanded(true)}>Show more</button>}
    {children}
    {actionsVisible && draft && <RelationshipEditor path={editor.path} draft={draft}
      onChanged={result => {
        if (draft.origin) setCreated(result.key)
        editor.onChanged()
      }} onClose={closeEditor} />}
  </section>
}

function graphNode({ key, title, url, type = 'ticket' }) {
  return { id: key, title, href: url, type }
}

export function RecordGraph({ focal, relationships, ready, children }) {
  const nodes = new Map()
  const edges = relationships.map(({ node, label, reverseLabel, incoming, directed }) => {
    nodes.set(node.key, graphNode(node))
    return { from: focal.key, to: node.key, label, reverseLabel, incoming, directed }
  })
  return <div className="record-graph">
    <NavigationLink id="record-graph" className="record-graph-open"
      href={`${focal.url}&section=record-relationships`}>
      <NavigationLabel>Back to detail</NavigationLabel>
    </NavigationLink>
    {nodes.size > 0 && <Suspense fallback={<ResourceStatus resource={{ pending: true }} label="relationship graph" />}>
      <GraphStage controls fit data={{ center: graphNode(focal), nodes: [...nodes.values()], edges }} />
    </Suspense>}
    <RecordRelationships relationships={relationships} ready={ready}>{children}</RecordRelationships>
  </div>
}

export function useTicketRelationships(record, enabled, revision) {
  const ticket = record?.task.key
  const path = enabled ? `/tasks/${encodeURIComponent(ticket)}/dependency-edges` : null
  const dependencies = useResource(path, revision)
  const knowledge = useLoadedPages(enabled ? '/knowledge' : null, { source: ticket }, revision)
  const waits = (dependencies.data?.items || []).map(({ source, target }) => source.key === ticket
    ? { label: 'Blocked by', reverseLabel: 'Blocks', directed: true, node: target, step: target.step }
    : { label: 'Blocks', reverseLabel: 'Blocked by', directed: true, incoming: true, node: source, step: target.step })
  const entries = (knowledge.data?.items || []).map(item => {
    const stage = item.staged_work?.find(change => change.source === ticket)
    return {
      label: stage ? 'Staged for' : 'Supported by',
      reverseLabel: stage ? 'Staged from' : 'Supports',
      node: { ...item, url: entryHref(item.key), type: 'knowledge' },
      status: stage && (stage.acknowledged_event_id ? 'Already covered' : stage.applied_event_id ? 'Applied'
        : stage.conflict ? 'Needs review' : 'Staged work'),
    }
  })
  const knowledgeKeys = new Set(entries.map(({ node }) => node.key))
  const manual = recordRelationshipRows(record)
  const manualIds = new Set(manual.map(({ node }) => String(node.id)))
  const related = (record?.related_tasks || []).filter(node => !knowledgeKeys.has(node.key) && !manualIds.has(String(node.id)))
    .map(node => ({ label: 'Related to', reverseLabel: 'Related to', node, legacy: true }))
  const goals = (record?.linked_goals || []).map(goal => ({
    label: 'Contributes to',
    reverseLabel: 'Linked work',
    node: {
      key: goal.ticket || goal.goal_id,
      title: goal.title,
      url: goal.ticket ? goalTicketHref(goal.ticket, goal.project) : goalsHref(goal.project, goal.goal_id),
      type: 'goal',
    },
  }))
  return {
    relationships: [...waits, ...manual, ...related, ...entries, ...goals],
    ready: !enabled || Boolean(dependencies.data && knowledge.data),
    status: enabled && <>
      <ResourceStatus resource={dependencies} label="dependencies" />
      <ResourceStatus resource={knowledge} label="linked Knowledge" />
      <LoadMore page={knowledge} label="linked Knowledge" />
    </>,
  }
}
