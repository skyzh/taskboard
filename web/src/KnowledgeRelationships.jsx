import React, { lazy, Suspense } from 'react'

const KnowledgeGraph = lazy(() => import('./KnowledgeGraph.jsx'))

export default function KnowledgeRelationships({ entry, revision }) {
  return <section className="knowledge-relationships" aria-label="Graph view">
    <h3>Graph view</h3>
    <Suspense fallback={<p className="section-message" role="status">Loading graph…</p>}>
      <KnowledgeGraph key={entry} entry={entry} revision={revision} />
    </Suspense>
  </section>
}
