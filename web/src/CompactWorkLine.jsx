import React from 'react'
import './compactWorkLine.css'

export default function CompactWorkLine({ title, metadata, detail, actions }) {
  return <div className="compact-work-line">
    {title}
    {metadata}
    {detail}
    {actions}
  </div>
}
