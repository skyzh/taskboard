import React, { lazy, Suspense } from 'react'

function GraphUnavailable() {
  return <p className="section-message" role="status">The graph could not load. Reload the page to try again.</p>
}

const KnowledgeGraph = lazy(() => import('./KnowledgeGraph.jsx').catch(() => ({ default: GraphUnavailable })))

export default function KnowledgeRelationships({ entry, revision }) {
  return <section className="knowledge-relationships" aria-label="Graph view">
    <h3>Graph view</h3>
    <Suspense fallback={<p className="section-message" role="status">Loading graph…</p>}>
      <KnowledgeGraph key={entry} entry={entry} revision={revision} />
    </Suspense>
  </section>
}
