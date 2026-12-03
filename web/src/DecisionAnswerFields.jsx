import React from 'react'
import { MarkdownInline } from './Markdown.jsx'

export const emptyAnswer = { choice: '', selectedChoices: [], other: false, note: '', details: '' }

export function answerIsIncomplete(choices, { choice, selectedChoices = [], other, note }, multiple) {
  const hasSelection = multiple ? selectedChoices.length > 0 : Boolean(choice)
  return (choices.length > 0 && !hasSelection && !other) || ((other || !choices.length) && !note.trim())
}

export function answerSelection(choices, { choice, selectedChoices, other }, multiple) {
  if (other) return { other: true }
  if (!choices.length) return {}
  return multiple ? { selected_choices: choices.filter(option => selectedChoices.includes(option)) } : { choice }
}

export function decisionAnswerBody(choices, answer, multiple) {
  return {
    note: answer.note.trim(), details: answer.details.trim(),
    ...answerSelection(choices, answer, multiple),
  }
}

export function SelectedChoices({ choices }) {
  if (!choices?.length) return null
  return <ul className="context-list" aria-label="Selected choices">
    {choices.map(option => <li key={option}><MarkdownInline text={option} links={false} /></li>)}
  </ul>
}

export default function DecisionAnswerFields({ id, choices, multiple, answer, disabled, onEdit, includeDetails = true, maxLength }) {
  const { choice, selectedChoices = [], other, note, details } = answer
  const requiresAnswer = other || !choices.length
  const type = multiple ? 'checkbox' : 'radio'

  function toggleOption(option, checked) {
    if (!multiple) return onEdit({ choice: option, other: false })
    onEdit({
      selectedChoices: checked ? [...selectedChoices, option] : selectedChoices.filter(selected => selected !== option),
      other: false,
    })
  }

  return (
    <>
      {choices.length > 0 && (
        <fieldset className="decision-choices" disabled={disabled}>
          <legend>{multiple ? 'Choose one or more options' : 'Choose an option'}</legend>
          {choices.map(option => (
            <label key={option}>
              <input type={type} name="decision-choice" value={option} required={!multiple}
                checked={!other && (multiple ? selectedChoices.includes(option) : option === choice)}
                onChange={event => toggleOption(option, event.target.checked)} />
              <span><MarkdownInline text={option} links={false} /></span>
            </label>
          ))}
          <label>
            <input type={type} name="decision-choice" value="" required={!multiple}
              checked={other} onChange={event => onEdit({ choice: '', selectedChoices: [], other: event.target.checked })} />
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
