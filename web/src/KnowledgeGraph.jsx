import React, { useEffect, useRef, useState } from 'react'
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

const GraphStage = React.memo(function GraphStage({ data, expanded }) {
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
      {data.nodes.map(node => <li key={node.id}>
        <BoardLink href={node.href} ref={element => {
          if (element) links.current.set(node.id, element)
          else links.current.delete(node.id)
        }} data-graph-node={node.id} onFocus={() => renderer.current?.focus(node.id)}
          onBlur={() => renderer.current?.focus(null)}>
          <span data-graph-title><MarkdownInline text={node.title} links={false} /></span>
          <span className="visually-hidden">
            {node.type === 'ticket' ? 'Ticket' : 'Knowledge entry'}. {describeNeighbor(node.id, data.center.id, data.edges)}.
          </span>
        </BoardLink>
      </li>)}
    </ul>
  </div>
}, (previous, next) => previous.expanded === next.expanded
  && JSON.stringify(previous.data) === JSON.stringify(next.data))

function ExpandedGraph({ data, onClose }) {
  const dialog = useRef(null)
  useEffect(() => { dialog.current?.showModal() }, [])
  return <dialog className="knowledge-graph-dialog" ref={dialog} onClose={onClose} aria-label="Expanded graph view">
    <GraphStage data={data} expanded />
    <button type="button" className="knowledge-graph-expand" aria-label="Close expanded graph"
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
    {expanded ? <ExpandedGraph data={data} onClose={closeExpanded} /> : <GraphStage data={data} expanded={false} />}
    <button type="button" className="knowledge-graph-expand" ref={expand} aria-label="Expand graph"
      onClick={() => setExpanded(true)}><Maximize2 size={16} aria-hidden="true" /></button>
    {data.truncated && <p className="section-message">Showing the first visible relationships.</p>}
  </div>
}
