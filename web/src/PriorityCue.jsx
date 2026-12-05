import React from 'react'
import './priorityCue.css'

export default function PriorityCue({ priority }) {
  if (priority !== 'high' && priority !== 'low') return null

  return <span className="priority-cue" data-priority={priority}>
    <span className="visually-hidden">Priority </span>{priority === 'high' ? 'High' : 'Low'}
  </span>
}
