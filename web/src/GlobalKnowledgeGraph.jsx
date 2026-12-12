import React, { lazy, Suspense, useCallback, useRef, useState } from 'react'
import { useKnowledgeGraphPreference } from './knowledgeGraphPreference.js'

const GlobalGraphDialog = lazy(() => import('./GlobalGraphDialog.jsx'))
const GlobalGraphPanel = lazy(() => import('./GlobalGraphDialog.jsx').then(module => ({ default: module.GlobalGraphPanel })))

export function FocusedGlobalGraph(props) {
  return <section className="knowledge-relationships" aria-label="Global graph">
    <Suspense fallback={<p className="section-message" role="status">Loading graph…</p>}>
      <GlobalGraphPanel {...props} fullView />
    </Suspense>
  </section>
}

function GlobalGraphTrigger({ project, projects, revision }) {
  const [open, setOpen] = useState(false)
  const trigger = useRef(null)
  const dismiss = useCallback(() => setOpen(false), [])

  function close() {
    setOpen(false)
    trigger.current?.focus()
  }

  return <>
    <button type="button" ref={trigger} onClick={() => setOpen(true)}>Global graph</button>
    {open && <Suspense fallback={<span role="status">Loading graph…</span>}>
      <GlobalGraphDialog project={project} projects={projects} revision={revision} onClose={close}
        onNavigate={dismiss} />
    </Suspense>}
  </>
}

export default function GlobalKnowledgeGraph({ alwaysAvailable, ...props }) {
  const preferred = useKnowledgeGraphPreference()
  return (alwaysAvailable || preferred) ? <GlobalGraphTrigger {...props} /> : null
}
