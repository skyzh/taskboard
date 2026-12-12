import React, { useId, useState } from 'react'
import { useResource } from './data.js'
import { Markdown } from './Markdown.jsx'
import { ResourceStatus } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

export function KnowledgePlacement({ item, onChanged }) {
  const advisoryId = useId()
  const currentArea = item.area || ''
  const [draft, setDraft] = useState(null)
  const [index, setIndex] = useState(false)
  const [savedAdvisory, setSavedAdvisory] = useState(null)
  const area = draft ?? currentArea
  const changed = area.trim() !== currentArea || index
  const warning = area.trim() && changed && item.placement_advisory
  const mutation = useTransitionRequest(result => {
    setDraft(null)
    setIndex(false)
    setSavedAdvisory(result.placement_advisory || null)
    onChanged()
  }, 'Knowledge area saved.')
  const canSave = area.trim() && changed && !mutation.blocked

  return (
    <details className="task-ownership">
      <summary>File in a Knowledge area</summary>
      <form className="ownership-form" data-reload-blocked={changed || mutation.blocked}
        onSubmit={event => {
          event.preventDefault()
          if (canSave) return mutation.submit(`/knowledge/${encodeURIComponent(item.key)}/placement`, { area: area.trim(), index })
        }}>
        <label>Area path
          <input value={area} required maxLength={240} disabled={mutation.blocked}
            onChange={event => { setDraft(event.target.value); setSavedAdvisory(null); mutation.clear() }} />
        </label>
        <label className="question-multiple-toggle">
          <input type="checkbox" checked={index} disabled={mutation.blocked}
            onChange={event => { setIndex(event.target.checked); setSavedAdvisory(null); mutation.clear() }} />
          Use this entry as the area index
        </label>
        <p>Separate nested area names with a slash. To create an area, set its index entry first.</p>
        {(warning || savedAdvisory) && <p id={advisoryId} role="note">{warning || savedAdvisory}</p>}
        <button type="submit" disabled={!canSave} aria-describedby={warning ? advisoryId : undefined}>
          {mutation.saving ? 'Saving…' : 'Save Knowledge area'}
        </button>
        <TransitionFeedback mutation={mutation} stableSuccess />
      </form>
    </details>
  )
}

export function KnowledgeStageReview({ change, revision }) {
  const [open, setOpen] = useState(false)
  const path = `/knowledge/${encodeURIComponent(change.entry)}/stages/${change.staged_event_id}`
  const review = useResource(open ? path : null, revision)

  return (
    <details className="task-ownership" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>Review proposal from {change.source}</summary>
      <ResourceStatus resource={review} label="the proposal" />
      {review.data && <>
        <h4>Current brief</h4>
        <Markdown text={review.data.current_brief} />
        <h4>Proposed brief</h4>
        <Markdown text={review.data.proposed_brief} />
        {review.data.conflict && <p>{review.data.conflict}</p>}
      </>}
    </details>
  )
}
