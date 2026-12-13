import React, { useId, useState } from 'react'

export default function ReportSearch({ label, query, change, count, children }) {
  const [expanded, setExpanded] = useState(false)
  const id = useId()
  return <>
    <div className="report-search">
      <input type="search" aria-label={label} placeholder="Search by title or ID" value={query}
        onChange={event => change(event.target.value)} />
      <button type="button" aria-expanded={expanded} aria-controls={id} onClick={() => setExpanded(!expanded)}>
        Filters{count > 0 && ' · ' + count}
      </button>
    </div>
    <div id={id} hidden={!expanded}><div className="report-filter-options">{children}</div></div>
  </>
}
