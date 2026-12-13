import React, { useCallback, useEffect, useState } from 'react'
import { GraphStage } from './KnowledgeGraph.jsx'
import { useResource } from './data.js'
import { appendGraph, graphPath } from './globalGraph.js'
import { ResourceStatus } from './shared.jsx'

function GlobalGraphContent({ scope, entry, revision, onNavigate, fullView, restoreLink }) {
  const [loaded, setLoaded] = useState(null)
  const current = loaded?.revision === revision ? loaded : null
  const cursor = current?.cursor
  const resource = useResource(current && !cursor ? null : graphPath(scope, entry, cursor), revision)
  const page = resource.data

  useEffect(() => {
    if (resource.pending || !page) return
    const next = entry ? page.next_after : page.next_cursor
    setLoaded({
      revision, cursor: next,
      data: appendGraph(current?.data, page),
      incomplete: page.truncated && !next,
    })
  }, [page, resource.pending, current, revision, entry])

  const data = [401, 403, 404].includes(resource.lastError?.status) ? null : loaded?.data
  const count = data?.nodes.length
  const total = entry ? `${entry} · ${count} ${count === 1 ? 'connection' : 'connections'}`
    : count === 1 ? '1 node loaded' : `All ${count} entries and tickets loaded`
  const partial = entry ? total : `${count} loaded`
  const followNode = useCallback(event => {
    onNavigate?.(event, { scope, entry })
  }, [onNavigate, scope, entry])
  return <>
    {!data && <ResourceStatus resource={resource} label="the global graph" />}
    {data && <>
      <div className="global-graph-status">
        <span role="status">
          {resource.error || current?.incomplete ? `${partial} · Partial graph`
            : cursor ? `${partial} · Connections may still appear` : total}
        </span>
        {resource.error && <button type="button" onClick={resource.retry}>Retry</button>}
      </div>
      {(data.nodes.length > 0 || (fullView && data.center)) &&
        <GraphStage data={data} fit stream={loaded.revision} controls expanded={!fullView}
          showList={fullView} restoreLink={restoreLink} onNavigate={followNode} />}
      {data.nodes.length === 0 && <p className="section-message">
        {entry ? 'No visible relationships.' : 'No visible Knowledge entries in this scope.'}
      </p>}
    </>}
  </>
}

export default function GlobalGraphPanel({ project, projects = [], revision, onNavigate, entry: initialEntry = '',
  fullView, restoreLink, selection, onSelection, pageView }) {
  const [localSelection, setLocalSelection] = useState(() => ({
    scope: restoreLink?.scope ?? project ?? '', entry: restoreLink?.entry ?? initialEntry,
  }))
  const { scope, entry } = selection ?? localSelection
  const select = onSelection ?? setLocalSelection
  const [input, setInput] = useState(entry)
  useEffect(() => setInput(entry), [entry])
  const target = input.trim().toUpperCase()
  return <>
    <div className="knowledge-global-graph-heading">
      {!pageView && <h2>Global graph</h2>}
      <label>Project <select value={scope} onChange={event => {
        setInput('')
        select({ scope: event.currentTarget.value, entry: '' })
      }}>
        <option value="">All projects</option>
        {projects.map(item => <option value={item.prefix} key={item.prefix}>{item.title || item.prefix}</option>)}
      </select></label>
      <form className="knowledge-graph-pages" onSubmit={event => {
        event.preventDefault()
        if (target && target !== entry) select({ scope, entry: target })
      }}>
        <label>Knowledge entry <input value={input} placeholder="T-123" maxLength={28}
          onChange={event => setInput(event.currentTarget.value)} /></label>
        <button type="submit" disabled={!target || target === entry}>Focus</button>
        {entry && <button type="button" onClick={() => {
          setInput('')
          select({ scope, entry: '' })
        }}>Show overview</button>}
      </form>
    </div>
    <GlobalGraphContent key={`${scope}:${entry}`} scope={scope} entry={entry}
      revision={revision} onNavigate={onNavigate} fullView={fullView}
      restoreLink={scope === restoreLink?.scope && entry === restoreLink.entry ? restoreLink : undefined} />
  </>
}
