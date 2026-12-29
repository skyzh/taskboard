import assert from 'node:assert/strict'
import test from 'node:test'
import { findReportTicket } from './reportReturn.js'

test('Back matches the original request or task even when a blocker occurs twice', () => {
  const href = '/tasks/tickets/2'
  const link = reportRow => ({ href, closest: () => ({ dataset: { reportRow } }) })
  const request = link('peer:7')
  const first = link('task:T-3')
  const second = link('task:T-4')
  const root = {
    querySelectorAll(selector) {
      assert.match(selector, /\.queued-asks a\[data-ticket-fragment\]/)
      assert.match(selector, /\.report-owner a\[data-ticket-fragment\]/)
      return [second, request, first]
    },
  }
  assert.equal(findReportTicket(root, { href, row: 'peer:7' }), request)
  assert.equal(findReportTicket(root, { href, row: 'task:T-3' }), first)
  assert.equal(findReportTicket(root, { href, row: 'task:T-5' }), undefined)
  assert.equal(findReportTicket(root, { href: '/tasks/tickets/3', row: 'peer:7' }), undefined)
})
