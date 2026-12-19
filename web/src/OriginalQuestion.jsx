import React from 'react'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { EvidenceLinks } from './shared.jsx'

export default function OriginalQuestion({ question }) {
  if (!question) return null
  const prompt = question.reason || question.note
  const choices = question.choices ?? question.context?.choices
  const details = question.details || question.context?.activity_details
  if (!prompt && !details && !choices?.length) return null
  return <details className="original-question">
    <summary>Original question and options</summary>
    <Markdown text={prompt} relatedTasks={question.related_tasks} />
    {details && <Markdown text={details} relatedTasks={question.related_tasks} />}
    {choices?.length > 0 ? <ul className="context-list">
      {choices.map(choice => <li key={choice}><MarkdownInline text={choice} links={false} /></li>)}
      {!choices.includes('Other') && <li>Other</li>}
    </ul> : <p>No options recorded.</p>}
    <EvidenceLinks links={question.links} />
  </details>
}
