import React, { useId } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { useLoadedPages, useResource } from './data.js'
import { entryHref } from './Knowledge.jsx'
import { MarkdownInline } from './Markdown.jsx'
import { LoadMore, ResourceStatus } from './shared.jsx'
import './recordGraph.css'

export function recordGraphHref(href) {
  const [anchor, query] = href.split('?', 2)
  const params = new URLSearchParams(query)
  params.set('graph', 'true')
  return `${anchor}?${params}`
}

function RecordNode({ node }) {
  return <BoardLink className="record-graph-node" href={node.url}>
    <span className="ticket-id">{node.key}</span>
    <MarkdownInline text={node.title || node.key} links={false} />
  </BoardLink>
}

export function RecordGraph({ focal, relationships, ready = true, children }) {
  const heading = useId()
  return <section className="record-graph" aria-labelledby={heading}>
    <h2 id={heading}>Relationships</h2>
    <div className="record-graph-focal"><RecordNode node={focal} /></div>
    {relationships.length > 0 ? <ul className="record-graph-branches" aria-label="Relationship list" role="list">
      {relationships.map(({ label, node, step }) => <li key={JSON.stringify([label, node.key, step?.position])}>
        <span className="record-graph-edge">{label}</span>
        <RecordNode node={node} />
        {step && <span className="record-graph-step">Step {step.position}. {step.label}</span>}
      </li>)}
    </ul> : ready && <p className="section-message">No visible relationships.</p>}
    {children}
  </section>
}

export function TicketRecordGraph({ record, detailHref, revision }) {
  const ticket = record.task.key
  const dependencies = useResource(`/tasks/${encodeURIComponent(ticket)}/dependency-edges`, revision)
  const knowledge = useLoadedPages('/knowledge', { source: ticket }, revision)
  const waits = (dependencies.data?.items || []).map(({ source, target }) => source.key === ticket
    ? { label: 'Waits for', node: target, step: target.step }
    : { label: 'Required by', node: source, step: target.step })
  const entries = (knowledge.data?.items || []).map(item => ({
    label: item.staged_work?.some(change => change.source === ticket) ? 'Staged for' : 'Linked Knowledge',
    node: { ...item, url: entryHref(item.key) },
  }))
  const knowledgeKeys = new Set(entries.map(({ node }) => node.key))
  const related = (record.related_tasks || []).filter(node => !knowledgeKeys.has(node.key))
    .map(node => ({ label: 'Related to', node }))
  const loading = [dependencies, knowledge].some(resource => resource.pending && !resource.data)
  return <RecordGraph focal={{ ...record.task, url: detailHref }}
    relationships={loading ? [] : [...waits, ...related, ...entries]}
    ready={Boolean(dependencies.data && knowledge.data)}>
    <ResourceStatus resource={dependencies} label="dependencies" />
    <ResourceStatus resource={knowledge} label="linked Knowledge" />
    <LoadMore page={knowledge} label="linked Knowledge" />
  </RecordGraph>
}
