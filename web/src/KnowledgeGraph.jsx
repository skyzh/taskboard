import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { Maximize2, X } from 'lucide-react'
import { BoardLink } from './BoardNavigation.jsx'
import { queryPath, useResource } from './data.js'
import { MarkdownInline } from './Markdown.jsx'
import { mountKnowledgeGraph } from './knowledgeGraphRenderer.js'
import { ResourceStatus } from './shared.jsx'
import { relationshipLabels } from './relationshipKinds.js'
import './knowledgeRelationships.css'

const edgeLabels = {
  ...relationshipLabels,
  stage: ['Staged work for', 'Staged from'],
  content: ['References', 'Referenced in the text of'],
  related: ['Related to', 'Listed as related by'],
  source: ['Links to', 'Linked from'],
}

function connectionsByNode(nodes, edges) {
  const records = new Map(nodes.map(node => [node.id, node]))
  const connections = new Map(nodes.map(node => [node.id, []]))
  for (const { from, to, type, label, reverseLabel } of edges) {
    const [outgoing, incoming] = label ? [label, reverseLabel] : edgeLabels[type] || edgeLabels.source
    connections.get(from).push({ label: outgoing, record: records.get(to), key: type + ':' + to })
    connections.get(to).push({ label: incoming, record: records.get(from), key: type + ':' + from })
  }
  return connections
}

export const GraphStage = React.memo(function GraphStage({ data, expanded, onNavigate, controls, showList, restoreLink, fit, stream }) {
  const descriptionPrefix = useId()
  const records = data.center ? [data.center, ...data.nodes] : data.nodes
  const connections = connectionsByNode(records, data.edges)
  const surface = useRef(null)
  const links = useRef(new Map())
  const renderer = useRef(null)
  // A global graph grows in place. Other graph views replace their data as a unit.
  const mountKey = stream ?? data
  const latest = useRef(data)
  const restored = useRef(null)
  const [failed, setFailed] = useState(false)

  useLayoutEffect(() => {
    const link = restoreLink && links.current.get(restoreLink.node)
    if (!link || restored.current === link) return
    const frame = window.requestAnimationFrame(() => {
      restored.current = link
      const dialog = link.closest('dialog')
      if (dialog) dialog.scrollTop = restoreLink.dialogScroll
      else window.scrollTo(0, restoreLink.pageScroll)
      link.closest('ul').scrollTop = restoreLink.listScroll
      link.focus({ preventScroll: true })
    })
    return () => window.cancelAnimationFrame(frame)
  }, [restoreLink, data])

  useEffect(() => {
    const controller = new AbortController()
    mountKnowledgeGraph(surface.current, data, {
      signal: controller.signal,
      links: links.current,
      reduceMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
      fit, globalView: stream != null,
    }).then(graph => {
      if (!controller.signal.aborted) {
        renderer.current = graph
        if (latest.current !== data) graph.append(latest.current)
        graph.focus(document.activeElement?.dataset.graphNode)
      }
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => {
      controller.abort()
      renderer.current?.destroy()
      renderer.current = null
    }
  }, [mountKey, fit])

  useEffect(() => {
    latest.current = data
    renderer.current?.append(data)
  }, [data])

  function keyDown(event) {
    if (event.key !== '+' && event.key !== '=' && event.key !== '-') return
    if (!renderer.current) return
    event.preventDefault()
    renderer.current.zoomBy(event.key === '-' ? 0.8 : 1.25)
  }

  const globalView = stream != null
  const zoom = controls && !failed && <div className={globalView ? 'global-graph-zoom' : 'record-graph-controls'}
    role="group" aria-label="Graph zoom">
    <button type="button" aria-label="Zoom out" onClick={() => renderer.current?.zoomBy(0.8)}>−</button>
    <button type="button" onClick={() => renderer.current?.resetZoom()}>{globalView ? 'Fit' : 'Reset'}</button>
    <button type="button" aria-label="Zoom in" onClick={() => renderer.current?.zoomBy(1.25)}>+</button>
  </div>
  return <div className="knowledge-graph-stage" data-expanded={expanded} data-failed={failed}
    data-show-list={showList || undefined} onKeyDown={keyDown}>
    {globalView && !failed && <div className="global-graph-tools">
      <span><span aria-hidden="true">●</span> Entry　<span aria-hidden="true">○</span> Ticket</span>
      {zoom}
    </div>}
    <div className="knowledge-graph-surface" ref={surface} />
    {failed && <p role="status">The graph could not be drawn. Use the relationship links below.</p>}
    <ul className="knowledge-graph-links" aria-label="Graph nodes">
      {data.nodes.map(node => {
        const descriptionId = descriptionPrefix + node.id
        const related = connections.get(node.id)
        return <li key={node.id}>
          <BoardLink href={node.href} ref={element => {
            if (element) links.current.set(node.id, element)
            else links.current.delete(node.id)
          }} data-graph-node={node.id} aria-describedby={descriptionId} onClick={onNavigate}
            onFocus={() => renderer.current?.focus(node.id)} onBlur={() => renderer.current?.focus(null)}>
            <span data-graph-title>{node.id}{' '}<MarkdownInline text={node.title} links={false} /></span>
            <span className="visually-hidden">
              {node.type === 'goal' ? 'Goal' : node.type === 'ticket' ? 'Ticket' : 'Knowledge entry'}.
            </span>
          </BoardLink>
          <span className="visually-hidden" id={descriptionId}>
            {related.length ? related.map(({ label, record, key }) => (
              <React.Fragment key={label + key}>
                {label} {record.id}{' '}<MarkdownInline text={record.title} links={false} />.{' '}
              </React.Fragment>
            )) : globalView && data.truncated ? 'Connections still loading.' : 'No visible connections.'}
          </span>
        </li>
      })}
    </ul>
    {!globalView && zoom}
  </div>
}, (previous, next) => previous.expanded === next.expanded
  && previous.controls === next.controls
  && previous.fit === next.fit
  && previous.stream === next.stream
  && previous.showList === next.showList
  && previous.restoreLink === next.restoreLink
  && previous.onNavigate === next.onNavigate
  && JSON.stringify(previous.data) === JSON.stringify(next.data))

export function KnowledgeGraphDialog({ label, closeLabel, onClose, children }) {
  const dialog = useRef(null)
  useEffect(() => { dialog.current?.showModal() }, [])
  return <dialog className="knowledge-graph-dialog" ref={dialog}
    onClose={onClose} aria-label={label}>
    {children}
    <button type="button" className="knowledge-graph-expand" aria-label={closeLabel}
      onClick={() => dialog.current.close()}><X size={19} aria-hidden="true" /></button>
  </dialog>
}

export function useGraphPage(path, filters, field, revision, initialCursors = []) {
  const [cursors, setCursors] = useState(initialCursors)
  const [paged, setPaged] = useState(initialCursors.length > 0)
  const resource = useResource(queryPath(path, { ...filters, [field]: cursors.at(-1) }), revision)
  const next = resource.data?.[`next_${field}`]
  return {
    resource,
    paged,
    cursors,
    previous: cursors.length ? () => setCursors(values => values.slice(0, -1)) : null,
    next: next ? () => {
      setPaged(true)
      setCursors(values => [...values, next])
    } : null,
  }
}

export function GraphPageButtons({ page, label }) {
  if (!page.paged && !page.next) return null
  return <div className="knowledge-graph-pages" role="group" aria-label={`Browse ${label}`}>
    <button type="button" aria-disabled={!page.previous} onClick={page.previous}>Previous {label}</button>
    <button type="button" aria-disabled={!page.next} onClick={page.next}>Next {label}</button>
  </div>
}

export default function KnowledgeGraph({ entry, revision }) {
  const page = useGraphPage(`/knowledge/${encodeURIComponent(entry)}/relationships`, {}, 'after', revision)
  const { resource } = page
  const { data } = resource
  const [expanded, setExpanded] = useState(false)
  const expand = useRef(null)
  function closeExpanded() {
    setExpanded(false)
    expand.current?.focus()
  }
  const content = <>
    <ResourceStatus resource={resource} label="relationships" />
    {data && (data.nodes.length ? <GraphStage data={data} expanded={expanded} />
      : <p className="section-message">No visible relationships.</p>)}
    <GraphPageButtons page={page} label="relationships" />
  </>
  return <div className="knowledge-relationship-graph">
    {expanded ? <KnowledgeGraphDialog label="Expanded graph view" closeLabel="Close expanded graph" onClose={closeExpanded}>
      {content}
    </KnowledgeGraphDialog> : content}
    {(data?.nodes.length > 0 || expanded) && <button type="button" className="knowledge-graph-expand" ref={expand}
      aria-label="Expand graph" onClick={() => setExpanded(true)}><Maximize2 size={16} aria-hidden="true" /></button>}
  </div>
}
