import React, { useEffect, useId, useRef, useState } from 'react'
import { Maximize2, X } from 'lucide-react'
import { BoardLink } from './BoardNavigation.jsx'
import { MarkdownInline } from './Markdown.jsx'
import { mountKnowledgeGraph } from './knowledgeGraphRenderer.js'
import './knowledgeRelationships.css'

function describeNeighbor(id, center, edges) {
  return edges.flatMap(({ from, to, type }) => {
    if (from === center && to === id) return type === 'stage' ? 'Staged from this entry' : 'Linked from this entry'
    if (to === center && from === id) return type === 'stage' ? 'Staged work for this entry' : 'Links to this entry'
    return []
  }).join('. ')
}

function connectionsByNode(nodes, edges) {
  const records = new Map(nodes.map(node => [node.id, node]))
  const connections = new Map(nodes.map(node => [node.id, []]))
  for (const { from, to, type } of edges) {
    connections.get(from).push({ label: type === 'stage' ? 'Staged work for' : 'Links to', record: records.get(to) })
    connections.get(to).push({ label: type === 'stage' ? 'Staged from' : 'Linked from', record: records.get(from) })
  }
  return connections
}

export const GraphStage = React.memo(function GraphStage({ data, expanded, onNavigate }) {
  const descriptionPrefix = useId()
  const connections = data.center ? null : connectionsByNode(data.nodes, data.edges)
  const surface = useRef(null)
  const links = useRef(new Map())
  const renderer = useRef(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    mountKnowledgeGraph(surface.current, data, {
      signal: controller.signal,
      links: links.current,
      reduceMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    }).then(graph => {
      if (!controller.signal.aborted) {
        renderer.current = graph
        renderer.current?.focus(document.activeElement?.dataset.graphNode)
      }
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => {
      controller.abort()
      renderer.current?.destroy()
      renderer.current = null
    }
  }, [data])

  function keyDown(event) {
    if (event.key !== '+' && event.key !== '=' && event.key !== '-') return
    if (!renderer.current) return
    event.preventDefault()
    renderer.current.zoomBy(event.key === '-' ? 0.8 : 1.25)
  }

  return <div className="knowledge-graph-stage" data-expanded={expanded} data-failed={failed} onKeyDown={keyDown}>
    <div className="knowledge-graph-surface" ref={surface} />
    {failed && <p role="status">The graph could not be drawn. Use the relationship links below.</p>}
    <ul className="knowledge-graph-links" aria-label="Graph nodes">
      {data.nodes.map(node => {
        const descriptionId = connections ? descriptionPrefix + node.id : undefined
        const related = connections?.get(node.id)
        return <li key={node.id}>
          <BoardLink href={node.href} ref={element => {
            if (element) links.current.set(node.id, element)
            else links.current.delete(node.id)
          }} data-graph-node={node.id} aria-describedby={descriptionId} onClick={onNavigate}
            onFocus={() => renderer.current?.focus(node.id)} onBlur={() => renderer.current?.focus(null)}>
            <span data-graph-title><MarkdownInline text={node.title} links={false} /></span>
            <span className="visually-hidden">
              {node.type === 'ticket' ? 'Ticket' : 'Knowledge entry'}.
              {data.center && ` ${describeNeighbor(node.id, data.center.id, data.edges)}.`}
            </span>
          </BoardLink>
          {related && <span className="visually-hidden" id={descriptionId}>
            {related.length ? related.map(({ label, record }) => (
              <React.Fragment key={label + record.id}>
                {label} <MarkdownInline text={record.title} links={false} />.{' '}
              </React.Fragment>
            )) : 'No visible connections.'}
          </span>}
        </li>
      })}
    </ul>
  </div>
}, (previous, next) => previous.expanded === next.expanded
  && previous.onNavigate === next.onNavigate
  && JSON.stringify(previous.data) === JSON.stringify(next.data))

export function KnowledgeGraphDialog({ label, closeLabel, onClose, children, global }) {
  const dialog = useRef(null)
  useEffect(() => { dialog.current?.showModal() }, [])
  return <dialog className="knowledge-graph-dialog" data-global={global || undefined} ref={dialog}
    onClose={onClose} aria-label={label}>
    {children}
    <button type="button" className="knowledge-graph-expand" aria-label={closeLabel}
      onClick={() => dialog.current.close()}><X size={19} aria-hidden="true" /></button>
  </dialog>
}

export default function KnowledgeGraph({ data }) {
  const [expanded, setExpanded] = useState(false)
  const expand = useRef(null)
  function closeExpanded() {
    setExpanded(false)
    expand.current?.focus()
  }
  return <div className="knowledge-relationship-graph">
    {expanded ? <KnowledgeGraphDialog label="Expanded graph view" closeLabel="Close expanded graph" onClose={closeExpanded}>
      <GraphStage data={data} expanded />
    </KnowledgeGraphDialog> : <GraphStage data={data} expanded={false} />}
    <button type="button" className="knowledge-graph-expand" ref={expand} aria-label="Expand graph"
      onClick={() => setExpanded(true)}><Maximize2 size={16} aria-hidden="true" /></button>
    {data.truncated && <p className="section-message">Showing the first visible relationships.</p>}
  </div>
}
