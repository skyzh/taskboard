import React, { useCallback, useEffect, useState } from 'react'
import { GraphPageButtons, GraphStage, useGraphPage } from './KnowledgeGraph.jsx'
import { ResourceStatus } from './shared.jsx'

function GlobalGraphContent({ scope, entry, revision, onNavigate, fullView, restoreLink }) {
  const page = useGraphPage('/knowledge/graph', { project: scope, entry }, entry ? 'after' : 'before',
    revision, restoreLink?.cursors)
  const { resource, cursors } = page
  const data = resource.data
  const followNode = useCallback(event => {
    onNavigate?.(event, cursors, { scope, entry })
  }, [onNavigate, cursors, scope, entry])
  return <>
    {!data && <ResourceStatus resource={resource} label="the global graph" />}
    {data && (data.nodes.length > 0 || (fullView && data.center)) &&
      <GraphStage data={data} fit={Boolean(fullView && data.center)}
        expanded={!fullView} showList={fullView} restoreLink={restoreLink} onNavigate={followNode} />}
    {data?.nodes.length === 0 && <p className="section-message">
      {entry ? 'No visible relationships.' : 'No visible Knowledge entries in this scope.'}
    </p>}
    <GraphPageButtons page={page} label={entry ? 'relationships' : 'entries'} />
    {!entry && data?.truncated && <p className="section-message">
      Focus a Knowledge entry to browse all of its relationships.
    </p>}
    {data && <ResourceStatus resource={resource} label="the global graph" />}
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
        select({ scope, entry: input.trim().toUpperCase() })
      }}>
        <label>Knowledge entry <input value={input} placeholder="T-123" maxLength={28}
          onChange={event => setInput(event.currentTarget.value)} /></label>
        <button type="submit" disabled={!input.trim()}>Focus</button>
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
