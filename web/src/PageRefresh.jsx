import React, { createContext, useContext, useLayoutEffect, useState } from 'react'
import { PageRefreshRegistration } from './readFeedback.js'

const PageActivity = createContext({ loading: 0, refreshing: 0 })

export function PageRefreshProvider({ children }) {
  const [count, setCount] = useState({ loading: 0, refreshing: 0 })
  return <PageRefreshRegistration.Provider value={setCount}>
    <PageActivity.Provider value={count}>{children}</PageActivity.Provider>
  </PageRefreshRegistration.Provider>
}

export default function PageRefreshAnnouncement({ loading, checking }) {
  const activity = useContext(PageActivity)
  const message = loading || activity.loading > 0 ? 'Loading this page…'
    : checking || activity.refreshing > 0 ? 'Refreshing this page…' : ''
  const [previousMessage, setPreviousMessage] = useState('')
  useLayoutEffect(() => {
    if (message) {
      setPreviousMessage(message)
      return
    }
    if (!previousMessage) return
    // A settled read can make the next section's read eligible after the same paint.
    let frame = window.requestAnimationFrame(() => {
      frame = window.requestAnimationFrame(() => setPreviousMessage(''))
    })
    return () => window.cancelAnimationFrame(frame)
  }, [message, previousMessage])
  const displayed = message || previousMessage

  return <>
    <span className="visually-hidden page-refresh-announcement" role="status">{displayed}</span>
    {displayed && <span className="page-loading-strip" aria-hidden="true" />}
  </>
}
