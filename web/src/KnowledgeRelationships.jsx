import React, { lazy, Suspense } from 'react'
import { useResource } from './data.js'
import { useKnowledgeGraphPreference } from './knowledgeGraphPreference.js'
import { ResourceStatus } from './shared.jsx'

const KnowledgeGraph = lazy(() => import('./KnowledgeGraph.jsx'))

export default function KnowledgeRelationships({ entry, revision }) {
  const enabled = useKnowledgeGraphPreference()
  const resource = useResource(enabled ? `/knowledge/${encodeURIComponent(entry)}/relationships` : null, revision)
  if (!enabled) return null

  return <section className="knowledge-relationships" aria-label="Graph view">
    <h3>Graph view</h3>
    <ResourceStatus resource={resource} label="relationships" />
    {resource.data && (resource.data.nodes.length
      ? <Suspense fallback={<p className="section-message" role="status">Loading graph…</p>}>
        <KnowledgeGraph key={entry} data={resource.data} />
      </Suspense>
      : <p className="section-message">No visible relationships.</p>)}
  </section>
}
