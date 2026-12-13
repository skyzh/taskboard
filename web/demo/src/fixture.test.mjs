import assert from 'node:assert/strict'
import test from 'node:test'
import { capturedAt, previewRequest } from './fixture.js'
import workflow from './workflow.json' with { type: 'json' }

const get = path => previewRequest(path, 'GET')

test('the historical walkthrough and the development workflow use separate projects', () => {
  const projects = get('/projects').items
  assert.deepEqual(projects.map(project => project.prefix), ['T', 'FLOW'])
  assert.equal(projects[1].title, 'FLOW · Development workflow fixture')
  assert.deepEqual(get('/tasks?project=T').items.map(task => task.key), ['T-4779'])
  assert.ok(get('/tasks?project=FLOW').items.every(task => task.key.startsWith('FLOW-')))
  assert.deepEqual(get('/tasks?scope=all&open_for_feedback=true').items, [])
  assert.equal(get('/activity/2').event.task_key, 'T-4779')
})

test('workflow tasks cover the board states and link a blocker to its source', () => {
  const taskStates = get('/tasks?project=FLOW').items.map(task => task.display_state || task.state)
  assert.deepEqual([...new Set(taskStates)].sort(),
    ['closed', 'done', 'human_review', 'in_progress', 'parked', 'ready', 'waiting'])
  const waits = get('/tasks?project=FLOW&state=waiting').items
  assert.deepEqual([...new Set(waits.map(task => task.wait_kind))].sort(), ['automation', 'ticket'])
  const blocked = waits.find(task => task.context.blocked_by)
  const [blocker] = blocked.blockers.tickets
  const dependency = get('/tasks/' + blocker.key)
  assert.equal(dependency.task.state, 'in_progress')
  const [wait] = get('/tasks/' + blocked.key + '/activity').items
  assert.equal(wait.id, blocked.event_id)
  assert.equal(get('/tasks/' + blocked.key + '/history/' + wait.id).event.id, wait.id)
})

test('queued and acknowledged asks resolve to a task and its requesting ticket', () => {
  const requests = get('/reports/request-log?project=FLOW').items
  const queued = requests.find(request => request.phase === 'asked')
  const finished = requests.find(request => request.phase === 'done')
  assert.ok(queued && finished)
  const detail = get('/tasks/' + queued.request_key)
  assert.equal(detail.task.peer_request.source_key, queued.source_key)
  assert.equal(detail.task.state, 'ready')
  const source = get('/tasks/' + queued.source_key).task
  assert.equal(source.state, 'waiting')
  assert.equal(source.blockers.tickets[0].key, queued.request_key)
  assert.ok(get('/activity/' + finished.response.id).event)
  assert.ok(get('/activity/' + finished.resolution.id).event)
})

test('the reviewer report shows the queued ask and the ask already in progress', () => {
  const reports = get('/reports?project=FLOW&view=active').items
  const reviewer = reports.find(report => report.profile.name === 'Blake')
  const asks = reviewer.tasks.filter(task => task.peer_request)
  assert.deepEqual(asks.map(task => task.peer_request.phase).sort(), ['asked', 'in_progress'])
  for (const task of asks) {
    assert.equal(task.peer_request.requester_name, 'Beacon')
    const source = get('/tasks/' + task.peer_request.source_key)
    assert.equal(source.task.state, 'waiting')
    assert.equal(source.task.context.peer_ask_ticket, task.key)
  }
})

test('the compact development report includes the blocker shown in the tour', () => {
  const reports = get('/reports?project=FLOW&view=active&summary=true').items
  const owner = reports.find(report => report.profile.name === 'Beacon')
  assert.deepEqual(owner.tasks.map(task => task.key), ['FLOW-6', 'FLOW-1', 'FLOW-4'])
  assert.ok(owner.task_count > owner.tasks.length)
})

test('the demo reader has no watches in any report scope', () => {
  for (const scope of ['project=T', 'project=FLOW', 'scope=all']) {
    assert.deepEqual(get('/reports?view=watching&' + scope).items, [])
    assert.ok(get('/reports?view=all&' + scope).items.length > 0)
  }
  assert.throws(() => previewRequest('/tasks/FLOW-1/watch', 'POST'), { status: 403 })
})

test('the fixture surfaces a decision and a staged Knowledge entry with original ticket links', () => {
  const [decision] = get('/notifications/needs-you?project=FLOW').items
  assert.equal(decision.kind, 'decision')
  assert.equal(get('/tasks/' + decision.ticket).task.state, 'human_review')
  const [area] = get('/knowledge/areas').areas
  const [entry] = get('/knowledge?entry=' + area.index).items
  const [stage] = entry.staged_work
  assert.equal(get('/tasks/' + stage.source).task.state, 'in_progress')
  assert.throws(() => previewRequest('/tasks/' + decision.ticket, 'POST'), { status: 403 })
})


test('the read-only demo suppresses content editing for both tickets and Knowledge', () => {
  const [area] = get('/knowledge/areas').areas
  for (const key of ['FLOW-1', area.index]) {
    const path = '/tasks/' + key
    const detail = get(path)
    assert.ok(detail.brief)
    assert.equal(detail.can_edit_details, false)
    assert.equal(detail.can_edit_checklist, false)
    assert.equal(detail.can_edit_checklist_text, false)
    assert.equal(detail.tag_editable, false)
    assert.equal(get('/tasks/' + detail.task.id).can_edit_details, false)
    assert.throws(() => previewRequest(path + '/details', 'POST'), { status: 403 })
  }
})

test('the read-only demo hides ownership controls even when the snapshot allows Reassign', () => {
  const source = workflow.records['FLOW-1'].detail
  assert.ok(source.ownership_actions.includes('reassign'))
  assert.ok(source.reassign_advisory)
  for (const id of [source.task.key, source.task.id]) {
    const detail = get('/tasks/' + id)
    assert.deepEqual(detail.ownership_actions, [])
    assert.equal(detail.reassign_advisory, null)
    assert.throws(() => previewRequest('/tasks/' + id + '/ownership', 'POST'), { status: 403 })
  }
})

test('all-project activity interleaves the fixtures by timestamp without changing anchors', () => {
  const { items } = get('/activity?scope=all&detail=all')
  assert.ok(items.some(item => item.task_key.startsWith('FLOW-')))
  assert.ok(items.some(item => item.task_key === 'T-4779'))
  const times = items.map(item => Date.parse(item.at))
  assert.deepEqual(times, [...times].sort((first, second) => second - first))
  assert.equal(get('/activity/1').event.task_key, 'T-4779')
})

test('all-project Reports and Tasks include the development workflow', () => {
  const { items } = get('/reports?scope=all&view=active&summary=true')
  assert.ok(items.some(report => report.profile.name === 'Loom'))
  assert.ok(items.some(report => report.tasks.some(task => task.key === 'FLOW-6')))
  assert.ok(get('/tasks?scope=all').items.some(task => task.key === 'FLOW-4'))
  assert.ok(get('/reports/request-log?scope=all').items.some(request => request.source_key.startsWith('FLOW-')))
})

test('the fictional Goal links work, Explore and a scheduled Review and stays read-only', () => {
  const [goal] = get('/goals?project=FLOW').items
  assert.deepEqual(get('/goals').items, [goal])
  assert.deepEqual(get('/goals?project=T').items, [])
  const path = '/tasks/' + goal.ticket + '/goal'
  const detail = get(path)
  assert.equal(detail.can_edit, false)
  assert.equal(workflow.goal.can_transfer_owner, true)
  for (const goalPath of [path, '/goals/' + goal.goal_id]) {
    assert.equal(get(goalPath).can_transfer_owner, false)
    assert.equal(get(goalPath).owner_transfer_advisory, null)
    assert.throws(() => previewRequest(goalPath + '/ownership', 'POST'), { status: 403 })
  }
  assert.ok(get('/tasks/' + detail.linked_work[0].ticket).task)
  const explore = detail.runs.find(run => run.action === 'advance')
  assert.match(get('/activity/' + explore.completed_event_id).event.note, /^Measured the task list/)
  const [review] = get(path + '/reviews').items
  assert.equal(review.state, 'completed')
  assert.match(review.result.note, /task list still takes too long/)
  assert.throws(() => previewRequest(path, 'POST'), { status: 403 })
})

test('the demo snapshot follows Goal creation, Explore and the scheduled Review', () => {
  const [goal] = get('/goals?project=FLOW').items
  const detail = get(`/tasks/${goal.ticket}/goal`)
  const creation = get(`/tasks/${goal.ticket}/activity`).items.find(event => event.action === 'add')
  const explore = detail.runs.find(run => run.action === 'advance')
  const [review] = detail.reviews.items
  const times = [creation.at, explore.completed_at, review.completed_at].map(value => Date.parse(value))
  const [created, explored, reviewed] = times
  assert.ok(created < explored && explored < reviewed)
  assert.ok(reviewed < Date.parse(capturedAt), 'The completed Review must precede the demo snapshot')
  for (const run of [explore, review]) {
    assert.equal(get('/activity/' + run.completed_event_id).event.at, run.completed_at)
  }
  assert.equal(get('/activity/5').event.at, '2026-11-24T06:45:00Z')
})

test('outcome days and links use the selected time zone', () => {
  for (const [timeZone, day, otherDay] of [
    ['UTC', '2026-11-24', '2026-11-23'],
    ['America/Los_Angeles', '2026-11-23', '2026-11-24'],
  ]) {
    const filters = new URLSearchParams({ project: 'FLOW', time_zone: timeZone })
    assert.deepEqual(get('/outcomes/days?' + filters).days, [day])
    assert.ok(get('/outcomes?' + filters + '&day=' + day).items.length > 0)
    assert.deepEqual(get('/outcomes?' + filters + '&day=' + otherDay).items, [])
    const { week } = get('/outcomes/days?' + filters + '&week_ending=2026-11-24')
    assert.equal(week.length, 7)
    assert.equal(week[0].day, '2026-11-18')
    assert.deepEqual(week.filter(item => item.count > 0), [
      { day, count: get('/outcomes?' + filters + '&day=' + day).items.length },
    ])
  }
})

test('Summary and Inbox share active workflow questions within scope', () => {
  const questions = '/notifications/inbox?view=unified&type=question&state=active&'
  for (const scope of ['project=FLOW', 'scope=all']) {
    const { items, actionable_count } = get(questions + scope)
    assert.equal(actionable_count, 1)
    assert.equal(items[0].key, 'decision:23')
    assert.equal(items[0].item.note, workflow.decisions[0].note)
  }
  assert.deepEqual(get(questions + 'project=T').items, [])
})
