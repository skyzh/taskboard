import React, { useId, useState } from 'react'
import { Bot, Clock3, Ticket, UserRound } from 'lucide-react'
import { BoardLink } from './BoardNavigation.jsx'
import { queryPath, useResource } from './data.js'
import { dependencyGraph } from './dependencyGraph.js'
import InlineMedia from './InlineMedia.jsx'
import { LastReported, ResourceStatus, Status, Timestamp } from './shared.jsx'
import { WaitAge } from './WaitAge.jsx'
import { waitTriggerLabel } from './workCopy.js'
import './dependency-view.css'

const nodeTypes = {
  ticket: { label: 'Ticket', Icon: Ticket },
  human: { label: 'Human', Icon: UserRound },
  agent: { label: 'Agent', Icon: Bot },
  trigger: { label: 'Trigger', Icon: Clock3 },
}

const missingTarget = {
  unavailable: 'Prerequisite unavailable',
  external: 'External condition',
  legacy: 'No verified prerequisite',
  timed: 'Scheduled recheck',
}

const scrollDirections = {
  ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1],
}

function scrollGraph(event) {
  const viewport = event.currentTarget
  const direction = scrollDirections[event.key]
  if (event.target !== viewport || !direction) return
  event.preventDefault()
  viewport.scrollBy(viewport.clientWidth * direction[0] / 2, viewport.clientHeight * direction[1] / 2)
}

function NodeName({ node }) {
  const { record } = node
  if (record.at) return <Timestamp at={record.at} />
  const title = record.step ? `${record.key} · Step ${record.step.position}. ${record.step.label}` : record.title || record.name || record.key
  const text = !record.step && node.type === 'ticket' ? `${record.key} · ${title}` : title
  return record.url ? <BoardLink href={record.url} title={text}>{text}</BoardLink> : <strong title={text}>{text}</strong>
}

function WaitLink({ item }) {
  const question = item.kind === 'question' && item.target
  const href = question ? item.target.url : item.wait?.url
  const label = question ? 'Open question' : 'Wait activity'
  return href ? <BoardLink href={href} aria-label={`${label} for ${item.source.key}`}>{label}</BoardLink>
    : <span>Wait activity unavailable</span>
}

function ActivityEvidence({ activity }) {
  if (!activity) return 'Activity unavailable'
  return <>
    <BoardLink href={activity.url}>{activity.ticket} · {activity.label}</BoardLink>
    <span className="dependency-activity-time"><Timestamp at={activity.at} /></span>
    {activity.summary && <span className="dependency-evidence-text">{activity.summary}</span>}
  </>
}

function WaitDetails({ item }) {
  const details = item.details
  if (!details) return <p>Wait details unavailable.</p>
  const trigger = item.wait_trigger
  const triggerKind = details.external_event ? 'external' : item.kind
  const label = waitTriggerLabel(trigger) || (triggerKind === 'question' ? 'Decision requested' : missingTarget[triggerKind])
  const criterion = trigger?.step ? `Step ${trigger.step.position}. ${trigger.step.label}`
    : trigger?.condition || details.external_criterion
  const prerequisite = item.target?.key && item.target.key !== item.source.key
  return (
    <dl className="dependency-wait-details">
      <dt>Reason</dt>
      <dd className="dependency-evidence-text">{details.reason || 'Reason unavailable'}</dd>
      <dt>Wait began</dt>
      <dd>{details.started_at ? <>
        <Timestamp at={details.started_at} />{' '}
        <WaitAge since={details.started_at} label={item.kind === 'question' ? 'Unanswered' : 'Waiting'} />
      </> : 'Start time unavailable'}</dd>
      {details.recheck_at && <><dt>Recheck</dt><dd><Timestamp at={details.recheck_at} /></dd></>}
      <dt>Trigger</dt>
      <dd>{label || 'Trigger unavailable'}{details.external_event && <span className="dependency-evidence-text">{details.external_event}</span>}</dd>
      <dt>Criterion</dt>
      <dd className="dependency-evidence-text">{criterion || (trigger?.kind === 'done' ? 'No separate criterion saved' : 'Criterion unavailable')}</dd>
      {item.needs_verification && <dd>Verify what must happen before this can resume.</dd>}
      <dt>Latest ticket activity</dt>
      <dd><ActivityEvidence activity={details.activity} /></dd>
      {prerequisite && <>
        <dt>Latest prerequisite activity</dt>
        <dd><ActivityEvidence activity={details.prerequisite_activity} /></dd>
      </>}
    </dl>
  )
}

function GraphNode({ node, verbose }) {
  const { Icon, label } = nodeTypes[node.type]
  const waiting = node.waiting
  const expanded = verbose && waiting
  return (
    <li className={`dependency-node dependency-node-${node.type}${expanded ? ' dependency-node-verbose' : ''}`}
      style={{ left: node.x, top: node.y, blockSize: node.height }}
      tabIndex={expanded ? 0 : undefined} aria-label={expanded ? `Wait details for ${waiting.source.key}` : undefined} data-node={node.id}>
      <div className="dependency-node-type">
        <span><InlineMedia><Icon size={15} aria-hidden="true" focusable="false" /></InlineMedia>{node.contributes ? 'Contributes to goal' : label}</span>
        {node.record.state && <Status state={node.record.state} />}
      </div>
      <div className="dependency-node-name"><NodeName node={node} /></div>
      <LastReported task={node.record} />
      {waiting && <div className="dependency-node-wait">
        {!verbose && waiting.wait_trigger && <span>{waitTriggerLabel(waiting.wait_trigger)}</span>}
        <WaitLink item={waiting} />
        {!verbose && !node.target && <span>{missingTarget[waiting.kind] || missingTarget.legacy}</span>}
      </div>}
      {expanded && <WaitDetails item={waiting} />}
    </li>
  )
}

export function DependencyGraph({ items, contributors, verbose = false }) {
  const arrow = useId()
  const graph = dependencyGraph(items, contributors, verbose)
  const nodes = new Map(graph.nodes.map(node => [node.id, node]))
  return (
    <>
      <p className="dependency-guide">{graph.edges.length > 0 && 'Each arrow points from a prerequisite to the waiting ticket it enables. '}
        Scroll or use the arrow keys to move around.</p>
      <div className="dependency-viewport" role="region" aria-label={contributors ? 'Goal dependency map' : 'Dependency graph'}
        tabIndex={0} onKeyDown={scrollGraph}>
        <div className="dependency-canvas" style={{
          width: graph.width, height: graph.height, '--dependency-card-width': `${graph.cardWidth}px`,
          '--dependency-card-height': `${graph.cardHeight}px`,
        }}>
          <svg className="dependency-connections" aria-hidden="true" width={graph.width} height={graph.height}>
            <defs>
              <marker id={arrow} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
                <path d="M 0 0 L 8 4 L 0 8 z" />
              </marker>
            </defs>
            {graph.edges.map(edge => (
              <path className="dependency-edge" key={edge.to} d={edge.path} data-from={edge.from} data-to={edge.to}
                markerEnd={`url(#${arrow})`} />
            ))}
          </svg>
          <ul className="dependency-nodes" aria-label="Dependency nodes" role="list">
            {graph.nodes.map(node => <GraphNode key={node.id} node={node} verbose={verbose} />)}
          </ul>
        </div>
      </div>
      {!contributors && <details className="dependency-list">
        <summary>View dependencies as a list</summary>
        <ul>
          {graph.nodes.filter(node => node.waiting).map(node => (
            <li key={node.id}>
              {node.target ? <p><NodeName node={nodes.get(node.target)} /> <LastReported task={nodes.get(node.target).record} /> enables <NodeName node={node} /></p>
                : <><p><NodeName node={node} /></p><p>{missingTarget[node.waiting.kind] || missingTarget.legacy}</p></>}
              {verbose ? <WaitDetails item={node.waiting} /> : <>
                {node.waiting.wait_trigger && <p><strong>{waitTriggerLabel(node.waiting.wait_trigger)}</strong></p>}
                {node.waiting.wait_trigger?.condition && <p className="wait-trigger-condition">{node.waiting.wait_trigger.condition}</p>}
              </>}
              {!verbose && node.waiting.needs_verification && <p>Verify what must happen before this can resume.</p>}
              <p><WaitLink item={node.waiting} /></p>
            </li>
          ))}
        </ul>
      </details>}
    </>
  )
}

export default function WaitDependencies({ project, revision }) {
  const [verbose, setVerbose] = useState(false)
  const route = project ? `/projects/${encodeURIComponent(project)}/dependency-edges` : '/dependency-edges'
  const page = useResource(queryPath(route, { details: verbose || undefined }), revision)
  return (
    <section className="feed-section wait-dependencies" aria-labelledby="wait-dependencies">
      <div className="page-heading"><h1 id="wait-dependencies">Dependencies</h1>
        <label className="dependency-detail-toggle">
          <input type="checkbox" checked={verbose} onChange={event => setVerbose(event.target.checked)} />
          Show wait details
        </label>
      </div>
      <ResourceStatus resource={page} label="dependencies" />
      {page.data && (page.data.items.length ? <DependencyGraph items={page.data.items} verbose={verbose} />
        : <p className="section-message">{project
          ? 'No Waiting tickets in this project.' : 'No Waiting tickets in the visible projects.'}</p>)}
    </section>
  )
}
