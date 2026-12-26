import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite
let InboxItem
let DecisionAnswerReceipt
before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  InboxItem = (await vite.ssrLoadModule('/src/UnifiedInbox.jsx')).InboxItem
  DecisionAnswerReceipt = (await vite.ssrLoadModule('/src/DecisionAnswerReceipt.jsx')).default
})
after(() => vite?.close())

const prompt = 'Which format should we use?'
const choices = ['CSV', 'JSON']
const answer = { event_id: 42, note: 'Use a spreadsheet.', other: true }

function checkDisclosure(markup) {
  const disclosures = /<details\b[^>]*>[\s\S]*?<\/details>/g
  const originals = markup.match(disclosures)?.filter(html => html.includes('Original question and options')) || []
  assert.equal(originals.length, 1)
  const [original] = originals
  assert.match(original, /^<details[^>]*><summary[^>]*>Original question and options<\/summary>/)
  assert.doesNotMatch(original, /^<details[^>]*\bopen\b/)
  assert.ok(original.includes(prompt))
  assert.match(original, /CSV[\s\S]*JSON[\s\S]*Other/)
  const visible = markup.replace(disclosures, '')
  assert.ok(visible.includes(answer.note))
  assert.ok(!visible.includes(prompt))
  assert.doesNotMatch(visible, /CSV|JSON/)
}

for (const verbose of [false, true]) {
  test(`open Inbox corrections show Edited in ${verbose ? 'verbose' : 'compact'} mode`, () => {
    for (const kind of ['request', 'decision']) {
      const item = kind === 'request'
        ? { task_key: 'T-7', task_title: 'Export report', sender: 'Avery', reason: prompt, choices }
        : { key: 'T-7', title: 'Export report', actor: 'Avery', note: prompt, context: { choices } }
      const row = { key: `${kind}:41`, kind, type: 'question', state: 'open', id: 41,
        at: '2026-11-26T17:00:00Z', item: { ...item, links: [] } }
      const render = () => renderToStaticMarkup(React.createElement(InboxItem, { row, verbose, project: 'T', selection: {} }))
      assert.doesNotMatch(render(), />Edited</)
      row.item.edited = true
      const edited = render()
      assert.equal(edited.match(/>Edited</g)?.length, 1)
      assert.ok(edited.includes(prompt))
    }
  })

  test(`answered Inbox Questions and Decisions keep the answer visible in ${verbose ? 'verbose' : 'compact'} mode`, () => {
    const common = { id: 41, task_id: 7, task_key: 'T-7', task_title: 'Export report', links: [] }
    for (const kind of ['request', 'decision']) {
      const item = kind === 'request'
        ? { ...common, sender: 'Avery', reason: prompt, choices, answer: answer.note }
        : { ...common, actor: 'Avery', note: prompt, context: { choices }, decision_request_id: 41 }
      const receipt = kind === 'request' ? { status: 'answered' } : { status: 'answered', answer }
      const row = { key: `${kind}:41`, kind, type: 'question', state: 'history', id: 41,
        at: '2026-11-26T17:00:00Z', item, receipt }
      checkDisclosure(renderToStaticMarkup(React.createElement(InboxItem, { row, verbose, project: 'T' })))
    }
  })
}

test('a decision receipt shows the saved prompt independently of answer versions and respects missing history', () => {
  const render = history => renderToStaticMarkup(React.createElement(DecisionAnswerReceipt, {
    path: '/tasks/T-7/decision/41', requestId: '41', receipt: { data: { status: 'answered', answer, history } },
  }))
  const history = {
    question: { event_id: 41, note: prompt, choices },
    versions: { items: [], next_cursor: null },
  }
  checkDisclosure(render(history))
  const legacy = render({ ...history, question: { event_id: 41, note: prompt } })
  assert.ok(legacy.includes(answer.note))
  assert.match(legacy, /No options recorded/)
  assert.doesNotMatch(legacy, /CSV|JSON|Other/)
  const explicit = render({ ...history, question: { ...history.question, choices: [...choices, 'Other'] } })
  assert.equal(explicit.match(/Other/g)?.length, 1)
  const limited = render(undefined)
  assert.ok(limited.includes(answer.note))
  assert.doesNotMatch(limited, /Original question and options|CSV|JSON|Edit answer/)
})

test('open ticket questions show configured urgency, effort and tags without inventing missing fields', async () => {
  const { TicketAskMetadata } = await vite.ssrLoadModule('/src/RequestMetadata.jsx')
  const render = row => renderToStaticMarkup(React.createElement(TicketAskMetadata, { row }))
  assert.equal(render({}), '')
  assert.doesNotMatch(render({ tags: ['release'] }), /ask-size|ask-bars/)
  const html = render({ tags: ['release'], urgency_level: 3, urgency_scale: 4, urgency_label: 'Review today',
    effort: 'M', points: 2, priority: 'high' })
  assert.match(html, /Review today · urgency 3 of 4/)
  assert.match(html, /Effort M · 2 points/)
  assert.match(html, /class="request-tag">release/)
})
