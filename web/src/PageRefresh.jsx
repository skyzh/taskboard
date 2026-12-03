import React, { createContext, useContext, useState } from 'react'
import { PageRefreshRegistration } from './readFeedback.js'

const PageRefreshing = createContext(false)

export function PageRefreshProvider({ children }) {
  const [count, setCount] = useState(0)
  return <PageRefreshRegistration.Provider value={setCount}>
    <PageRefreshing.Provider value={count > 0}>{children}</PageRefreshing.Provider>
  </PageRefreshRegistration.Provider>
}

export function usePageRefreshing() {
  return useContext(PageRefreshing)
}

export default function PageRefreshAnnouncement({ loading, hasBoardUpdates }) {
  const refreshing = usePageRefreshing()
  return <span className="visually-hidden page-refresh-announcement" role="status"
    data-refreshing={refreshing ? (hasBoardUpdates ? 'board' : 'public') : undefined}>
    {loading ? 'Loading this page…' : refreshing ? 'Refreshing this page…' : ''}
  </span>
}
