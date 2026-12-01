import React from 'react'
import { LoaderCircle } from 'lucide-react'

export default function AcknowledgmentProgress({ label }) {
  return <span className="acknowledgment-status" role="status">
    {label && <>
      <LoaderCircle size={16} aria-hidden="true" />
      <span className="visually-hidden">{label}</span>
    </>}
  </span>
}
