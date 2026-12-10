import React, { useState } from 'react'
import { GraphPageButtons, GraphStage, KnowledgeGraphDialog, useGraphPage } from './KnowledgeGraph.jsx'
import { ResourceStatus } from './shared.jsx'

function GlobalGraphContent({ scope, entry, revision, onNavigate }) {
  const page = useGraphPage('/knowledge/graph', { project: scope, entry }, entry ? 'after' : 'before', revision)
  const { resource } = page
  const data = resource.data
  return <>
    <ResourceStatus resource={resource} label="the global graph" />
    {data && (data.nodes.length ? <GraphStage data={data} expanded onNavigate={onNavigate} />
      : <p className="section-message">{entry ? 'No visible relationships.' : 'No visible Knowledge entries in this scope.'}</p>)}
    <GraphPageButtons page={page} label={entry ? 'relationships' : 'entries'} />
    {!entry && data?.truncated && <p className="section-message">
      Focus a Knowledge entry to browse all of its relationships.
    </p>}
  </>
}

export default function GlobalGraphDialog({ project, projects = [], revision, onClose, onNavigate }) {
  const [scope, setScope] = useState(project || '')
  const [entry, setEntry] = useState('')
  const [input, setInput] = useState('')
  return <div className="knowledge-relationships">
    <KnowledgeGraphDialog label="Global graph" closeLabel="Close global graph" onClose={onClose} global>
      <div className="knowledge-global-graph-heading">
        <h2>Global graph</h2>
        <label>Project <select value={scope} onChange={event => {
          setScope(event.currentTarget.value)
          setEntry('')
        }}>
          <option value="">All projects</option>
          {projects.map(item => <option value={item.prefix} key={item.prefix}>{item.title || item.prefix}</option>)}
        </select></label>
        <form className="knowledge-graph-pages" onSubmit={event => {
          event.preventDefault()
          setEntry(input.trim().toUpperCase())
        }}>
          <label>Knowledge entry <input value={input} placeholder="T-123" maxLength={28}
            onChange={event => setInput(event.currentTarget.value)} /></label>
          <button type="submit" disabled={!input.trim()}>Focus</button>
          {entry && <button type="button" onClick={() => {
            setInput('')
            setEntry('')
          }}>Show overview</button>}
        </form>
      </div>
      <GlobalGraphContent key={`${scope}:${entry}`} scope={scope} entry={entry}
        revision={revision} onNavigate={onNavigate} />
    </KnowledgeGraphDialog>
  </div>
}
