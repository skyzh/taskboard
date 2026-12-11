import React, { lazy, Suspense } from 'react'
import { useKnowledgeGraphPreference } from './knowledgeGraphPreference.js'

const KnowledgeGraph = lazy(() => import('./KnowledgeGraph.jsx'))

export default function KnowledgeRelationships({ entry, revision, fullView, onNavigate, restoreLink }) {
  const enabled = useKnowledgeGraphPreference()
  if (!enabled && !fullView) return null

  return <section className="knowledge-relationships" aria-label="Graph view">
    <h3>Graph view</h3>
    <Suspense fallback={<p className="section-message" role="status">Loading graph…</p>}>
      <KnowledgeGraph key={entry} entry={entry} revision={revision} fullView={fullView}
        onNavigate={onNavigate} restoreLink={restoreLink} />
    </Suspense>
  </section>
}
