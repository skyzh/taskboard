import React from 'react'

export default function OverviewListRow({ title, children, heading: Heading = 'h2', headingId }) {
  return <li className="overview-list-row">
    <Heading id={headingId} tabIndex={headingId ? -1 : undefined}>{title}</Heading>
    {children}
  </li>
}
