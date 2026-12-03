import React from 'react'

export default function OverviewListRow({ title, children }) {
  return <li className="overview-list-row">
    <h2>{title}</h2>
    {children}
  </li>
}
