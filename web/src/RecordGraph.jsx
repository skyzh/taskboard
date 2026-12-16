import React, { lazy, Suspense, useEffect, useId, useRef, useState } from 'react'
import { BoardLink, NavigationLabel, NavigationLink } from './BoardNavigation.jsx'
import { useLoadedPages, useResource } from './data.js'
import { entryHref } from './Knowledge.jsx'
import { MarkdownInline } from './Markdown.jsx'
import { goalsHref, goalTicketHref } from './projectScope.js'
import { LoadMore, ResourceStatus } from './shared.jsx'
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

// Older responses can have only the Goal projection. Prefer its local
// navigation and progress when the same ticket also has a relationship row.
export function recordRelationshipRows(record, projections = []) {
  const pending = new Map(projections.map(row => [row.ticketKey || row.node.key, row]))
  const rows = [...(record?.relationships || []), ...(record?.peer_relationships || [])].map(relationship => {
    const { direction, kind, target } = relationship
    if (kind === 'contributes_to' && pending.has(target.key)) {
      const row = pending.get(target.key)
      pending.delete(target.key)
      return { ...row, node: { ...row.node, id: target.id }, relationshipId: relationship.id }
    }
    const incoming = direction === 'incoming'
    const [forward, reverse] = relationshipLabels[kind] || manualKinds.related_to
    return {
      label: incoming ? reverse : forward, reverseLabel: incoming ? forward : reverse,
      incoming, directed: forward !== reverse, node: { ...target, type: target.record_kind },
      relationshipId: kind === 'peer_request' ? undefined : relationship.id,
    }
  })
  return [...rows, ...pending.values()]
}

export function DetailRelationships(props) {
  if (!props.graphHref && !props.relationships.length) return null
  return <RecordRelationships {...props} />
}

// Group only the visible ticket list. The graph still needs every edge.
function ticketRows(relationships) {
  const rows = new Map()
  for (const relation of relationships) {
    const { node } = relation
    const key = node.type === 'goal' ? relation : node.key
    if (!rows.has(key)) rows.set(key, [])
    rows.get(key).push(relation)
  }
  return [...rows.values()]
}

function RecordRelationships({ relationships, groupTickets, initialLimit = Infinity, ready = true, graphHref, children }) {
  const heading = useId()
  const firstExtra = useRef(null)
  const [expanded, setExpanded] = useState(false)
  const groups = groupTickets ? ticketRows(relationships) : relationships.map(row => [row])
  const limited = !expanded && groups.length > initialLimit
  const rows = limited ? groups.slice(0, initialLimit) : groups
  useEffect(() => {
    if (expanded) firstExtra.current?.querySelector('a')?.focus()
  }, [expanded])
  return <section className="record-relationships" aria-labelledby={heading}>
    <header>
      <h2 id={heading}>Relationships</h2>
      {graphHref && <NavigationLink id="record-relationships" className="record-graph-open"
        href={graphHref}><NavigationLabel>Open graph</NavigationLabel></NavigationLink>}
    </header>
    {relationships.length > 0 ? <ul className="record-relationship-list" aria-label="Relationship list" role="list">
      {rows.map((group, index) => {
        const { node, relationshipId, label } = group[0]
        const labels = [...new Set(group.map(row => row.label))]
        return <li ref={index === initialLimit ? firstExtra : undefined} key={relationshipId ?? JSON.stringify([label, node.key, group[0].step?.position])}>
          {labels.map((text, i) => <React.Fragment key={text}>
            {i > 0 && ' · '}<span className="record-relationship-label">{text}</span>
          </React.Fragment>)}{' '}
          <RecordLink node={node} />
          {group.map(({ step, status, details }, i) => <React.Fragment key={i}>
            {step && <span className="record-relationship-status">{' · '}Step {step.position}. {step.label}</span>}
            {status && <span className="record-relationship-status">{' · '}{status}</span>}
            {details && <div className="record-relationship-details">{details}</div>}
          </React.Fragment>)}
        </li>
      })}
    </ul> : ready && <p className="section-message">No visible relationships.</p>}
    {limited && <button type="button" onClick={() => setExpanded(true)}>Show more</button>}
    {children}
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
  const goals = (record?.linked_goals || []).map(goal => ({
    directed: true,
    ticketKey: goal.ticket || goal.legacy_ticket,
    label: 'Contributes to',
    reverseLabel: 'Linked work',
    node: {
      key: goal.ticket || goal.goal_id,
      title: goal.title,
      url: goal.ticket ? goalTicketHref(goal.ticket, goal.project) : goalsHref(goal.project, goal.goal_id),
      type: 'goal',
    },
  }))
  const manual = recordRelationshipRows(record, goals)
  const manualIds = new Set(manual.map(({ node }) => String(node.id)))
  const related = (record?.related_tasks || []).filter(node => !knowledgeKeys.has(node.key) && !manualIds.has(String(node.id)))
    .map(node => ({ label: 'Related to', reverseLabel: 'Related to', node, legacy: true }))
  return {
    relationships: [...waits, ...manual, ...related, ...entries],
    ready: !enabled || Boolean(dependencies.data && knowledge.data),
    status: enabled && <>
      <ResourceStatus resource={dependencies} label="dependencies" />
      <ResourceStatus resource={knowledge} label="linked Knowledge" />
      <LoadMore page={knowledge} label="linked Knowledge" />
    </>,
  }
}
