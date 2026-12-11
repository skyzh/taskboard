import React, { useId, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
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

export function KnowledgeStageReview({ change, revision, canApply, onChanged }) {
  const [open, setOpen] = useState(false)
  const path = `/knowledge/${encodeURIComponent(change.entry)}/stages/${change.staged_event_id}`
  const review = useResource(open ? path : null, revision)
  const mutation = useTransitionRequest(onChanged, 'Knowledge proposal applied.')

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
        {canApply && (review.data.can_reconcile ? (
          <button type="button" disabled={mutation.blocked} onClick={() =>
            mutation.submit(`${path}/apply`, { entry_revision: review.data.entry_revision })}>
            {mutation.saving ? 'Applying…' : 'Apply proposal'}
          </button>
        ) : !review.data.conflict && <p>This proposal is unavailable for application.</p>)}
      </>}
      <TransitionFeedback mutation={mutation} />
    </details>
  )
}

export function KnowledgeReconciliation({ projects, entryLink, onChanged }) {
  const [selection, setSelection] = useState('')
  const [receipt, setReceipt] = useState(null)
  const project = projects.find(item => item.prefix === selection)?.prefix ?? projects[0]?.prefix
  const mutation = useTransitionRequest(result => {
    setReceipt(result)
    onChanged()
  })

  return (
    <details className="panel knowledge-create">
      <summary>Apply settled proposals</summary>
      <form className="ownership-form" data-reload-blocked={mutation.blocked}
        onSubmit={event => {
          event.preventDefault()
          if (!project || mutation.blocked) return
          setReceipt(null)
          return mutation.submit(`/projects/${encodeURIComponent(project)}/knowledge/reconcile`, {})
        }}>
        <label>Project
          <select value={project} disabled={mutation.blocked}
            onChange={event => { setSelection(event.target.value); setReceipt(null); mutation.clear() }}>
            {projects.map(item => <option key={item.prefix} value={item.prefix}>{item.title}</option>)}
          </select>
        </label>
        <p>Apply settled, nonconflicting Knowledge proposals across this project.</p>
        <button type="submit" disabled={!project || mutation.blocked}>
          {mutation.saving ? 'Applying…' : 'Apply settled proposals'}
        </button>
        <TransitionFeedback mutation={mutation} />
        {receipt && <p role="status">{receipt.receipt}</p>}
        {receipt?.unresolved?.length > 0 && (
          <ul className="context-list" aria-label="Unresolved Knowledge proposals" role="list">
            {receipt.unresolved.map(({ entry, source, reason, review_event_id }) => (
              <li key={`${entry}:${source}:${review_event_id ?? ''}`}>
                <BoardLink href={entryLink(entry)}>{entry}</BoardLink> · From {source} · {reason}
              </li>
            ))}
          </ul>
        )}
      </form>
    </details>
  )
}
