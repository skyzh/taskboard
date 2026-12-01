import React from 'react'
import { MarkdownInline } from './Markdown.jsx'

export const emptyAnswer = { choice: '', other: false, note: '', details: '' }

export function answerIsIncomplete(choices, { choice, other, note }) {
  return (choices.length > 0 && !choice && !other) || ((other || !choices.length) && !note.trim())
}

export function decisionAnswerBody(choices, { choice, other, note, details }) {
  return {
    note: note.trim(), details: details.trim(),
    ...(other ? { other: true } : choices.length && { choice }),
  }
}

export default function DecisionAnswerFields({ id, choices, answer, disabled, onEdit, includeDetails = true, maxLength }) {
  const { choice, other, note, details } = answer
  const requiresAnswer = other || !choices.length
  return (
    <>
      {choices.length > 0 && (
        <fieldset className="decision-choices" disabled={disabled}>
          <legend>Choose an option</legend>
          {choices.map(option => (
            <label key={option}>
              <input type="radio" name="decision-choice" value={option}
                checked={!other && option === choice} onChange={() => onEdit({ choice: option, other: false })} required />
              <span><MarkdownInline text={option} links={false} /></span>
            </label>
          ))}
          <label>
            <input type="radio" name="decision-choice" value=""
              checked={other} onChange={() => onEdit({ choice: '', other: true })} required />
            <span>Other (write an answer)</span>
          </label>
        </fieldset>
      )}
      <label>
        {requiresAnswer ? 'Answer' : 'Answer (optional)'}
        <textarea rows={4} value={note} maxLength={maxLength} aria-describedby={`decision-answer-format-${id}`}
          onChange={event => onEdit({ note: event.target.value })} disabled={disabled} required={requiresAnswer} />
      </label>
      <p className="field-guidance-help" id={`decision-answer-format-${id}`}>Supports multiline text and Markdown.</p>
      {includeDetails && <>
        <label>
          Details (optional)
          <textarea rows={3} value={details} aria-describedby={`decision-details-format-${id}`}
            onChange={event => onEdit({ details: event.target.value })} disabled={disabled} />
        </label>
        <p className="field-guidance-help" id={`decision-details-format-${id}`}>Block Markdown, including fenced Mermaid diagrams.</p>
      </>}
    </>
  )
}
