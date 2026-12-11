import React, { lazy, Suspense, useCallback, useRef, useState } from 'react'
import { useKnowledgeGraphPreference } from './knowledgeGraphPreference.js'

const GlobalGraphDialog = lazy(() => import('./GlobalGraphDialog.jsx'))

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
