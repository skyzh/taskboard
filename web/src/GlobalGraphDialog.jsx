import React, { useState } from 'react'
import { queryPath, useResource } from './data.js'
import { GraphStage, KnowledgeGraphDialog } from './KnowledgeGraph.jsx'
import { ResourceStatus } from './shared.jsx'

function GlobalGraphContent({ scope, revision, onNavigate }) {
  const resource = useResource(queryPath('/knowledge/graph', { project: scope || undefined }), revision)
  const data = resource.data
  return <>
    <ResourceStatus resource={resource} label="the global graph" />
    {data && (data.nodes.length ? <GraphStage data={data} expanded onNavigate={onNavigate} />
      : <p className="section-message">No visible Knowledge entries in this scope.</p>)}
    {data?.truncated && <p className="section-message">Showing the first visible relationships.</p>}
  </>
}

export default function GlobalGraphDialog({ project, projects = [], revision, onClose, onNavigate }) {
  const [scope, setScope] = useState(project || '')
  return <div className="knowledge-relationships">
    <KnowledgeGraphDialog label="Global graph" closeLabel="Close global graph" onClose={onClose} global>
      <div className="knowledge-global-graph-heading">
        <h2>Global graph</h2>
        <label>Project <select value={scope} onChange={event => setScope(event.currentTarget.value)}>
          <option value="">All projects</option>
          {projects.map(item => <option value={item.prefix} key={item.prefix}>{item.title || item.prefix}</option>)}
        </select></label>
      </div>
      <GlobalGraphContent key={scope} scope={scope} revision={revision} onNavigate={onNavigate} />
    </KnowledgeGraphDialog>
  </div>
}
