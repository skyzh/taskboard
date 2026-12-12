import React, { lazy, Suspense, useCallback } from 'react'
import { BackLink, BoardLink, useBoardLocation } from './BoardNavigation.jsx'
import { knowledgeGraphHref } from './boardRoutes.js'
import { useKnowledgeGraphPreference } from './knowledgeGraphPreference.js'
import { projectHref } from './projectScope.js'
import { ResourceStatus } from './shared.jsx'

const GlobalGraphPanel = lazy(() => import('./GlobalGraphPanel.jsx'))

export function FocusedGlobalGraph(props) {
  return <section className="knowledge-relationships" aria-label="Global graph">
    <Suspense fallback={<p className="section-message" role="status">Loading graph…</p>}>
      <GlobalGraphPanel {...props} fullView />
    </Suspense>
  </section>
}

export function GlobalKnowledgeGraphPage({ project, projects, entry, revision, readable, session, login }) {
  const board = useBoardLocation()
  const { state } = board.location
  const returnHref = state?.knowledgeOrigin ?? projectHref('#knowledge', project || 'all')
  const rememberLink = useCallback((event, cursors, selection) => {
    if (event.defaultPrevented || event.button !== 0
      || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    const link = event.currentTarget
    window.history.replaceState({ ...window.history.state, globalGraphLink: {
      node: link.dataset.graphNode, cursors, ...selection,
      pageScroll: window.scrollY, listScroll: link.closest('ul').scrollTop,
    } }, '')
  }, [])

  return <section className="knowledge-relationships" aria-labelledby="knowledge-graph">
    <BackLink href={returnHref}>Back to Brain</BackLink>
    <h1 id="knowledge-graph" tabIndex={-1}>Global graph</h1>
    {readable ? <Suspense fallback={<p className="section-message" role="status">Loading graph…</p>}>
      <GlobalGraphPanel pageView fullView projects={projects} revision={revision}
        selection={{ scope: project ?? '', entry }} onNavigate={rememberLink}
        restoreLink={window.history.state?.globalGraphLink}
        onSelection={({ scope, entry }) => board.navigate(knowledgeGraphHref(scope, entry), {
          replace: true, reveal: false, state,
        })} />
    </Suspense> : <>
      <ResourceStatus resource={session} label="your session" />
      {!session.pending && !session.error && <p className="section-message">
        <a href={login}>Sign in</a> to view the global graph.
      </p>}
    </>}
  </section>
}

export default function GlobalKnowledgeGraph({ alwaysAvailable, project }) {
  const board = useBoardLocation()
  const preferred = useKnowledgeGraphPreference()
  return (alwaysAvailable || preferred) ? <BoardLink href={knowledgeGraphHref(project)}
    state={board ? { knowledgeOrigin: '#' + board.rawFragment } : undefined}>Global graph</BoardLink> : null
}
