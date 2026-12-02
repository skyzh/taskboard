import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite
let GoalSchedules

before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  })
  ;({ GoalSchedules } = await vite.ssrLoadModule('/src/Goals.jsx'))
})

after(() => vite?.close())

const review = {
  schedule_id: 'G-1-review', action: 'review', state: 'active', cadence: 'daily',
  local_time: '09:30', time_zone: 'America/Los_Angeles', legacy_ticket: 'T-1',
}
const native = {
  schedule_id: 'S-1', action: 'review', state: 'active', cadence: 'daily',
  local_time: '10:30', time_zone: 'America/Los_Angeles',
}

function content(schedules, canEdit = true, signedIn = true) {
  return renderToStaticMarkup(React.createElement(GoalSchedules, {
    goal: { can_edit: canEdit, schedules }, path: '/goals/G-1', onChanged() {}, signedIn,
  }))
}

test('links a ticket-owned Review to its schedule control and keeps native schedule editing', () => {
  const html = content([review, native])
  assert.match(html, /href="#task-T-1">Review schedule on T-1<\/a>/)
  assert.equal((html.match(/<summary>Edit schedule<\/summary>/g) || []).length, 1)
  assert.match(html, /<summary>Add schedule<\/summary>/)
  assert.doesNotMatch(content([review]), /<summary>Edit schedule<\/summary>/)
  const reader = content([review, native], false)
  assert.match(reader, /href="#task-T-1">Review schedule on T-1<\/a>/)
  assert.doesNotMatch(reader, /<summary>(Edit|Add) schedule<\/summary>/)
  const publicGoal = content([review, native], false, false)
  assert.match(publicGoal, /Daily at <time dateTime="09:30">09:30<\/time>/)
  assert.doesNotMatch(publicGoal, /Review schedule on T-1|<summary>(Edit|Add) schedule<\/summary>/)
})
