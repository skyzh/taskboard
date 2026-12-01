import React, { createContext, useContext, useState } from 'react'
import { LoaderCircle } from 'lucide-react'
import { PageRefreshRegistration } from './readFeedback.js'

const PageRefreshing = createContext(false)

export function PageRefreshProvider({ children }) {
  const [count, setCount] = useState(0)
  return <PageRefreshRegistration.Provider value={setCount}>
    <PageRefreshing.Provider value={count > 0}>{children}</PageRefreshing.Provider>
  </PageRefreshRegistration.Provider>
}

export default function PageRefreshIndicator() {
  const refreshing = useContext(PageRefreshing)
  return <span className="page-refresh-progress" data-refreshing={refreshing || undefined} role="status">
    {refreshing && <>
      <LoaderCircle aria-hidden="true" />
      <span className="visually-hidden">Refreshing this page…</span>
    </>}
  </span>
}
