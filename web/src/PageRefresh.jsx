import React from 'react'
import { LoaderCircle } from 'lucide-react'

export default function PageRefreshIndicator({ refreshing }) {
  return <span className="page-refresh-progress" data-refreshing={refreshing || undefined} role="status">
    {refreshing && <>
      <LoaderCircle aria-hidden="true" />
      <span className="visually-hidden">Loading this page…</span>
    </>}
  </span>
}
