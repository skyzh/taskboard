import React from 'react'

export default function ReportSearch({ label, query, change, children }) {
  return <>
    <div className="report-search">
      <input type="search" aria-label={label} placeholder="Search by title or ID" value={query}
        onChange={event => change(event.target.value)} />
    </div>
    <div className="report-filter-options">{children}</div>
  </>
}
