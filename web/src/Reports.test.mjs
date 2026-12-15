import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite
let ProjectLinks
let ReportRequests
let AssigneeReport
let AssigneeReportList
let QueuedAsksContent
let relativeAge
let watchReportTime
let TimeZoneContext
let createTimeZoneFormatters
before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  const reportModule = await vite.ssrLoadModule('/src/Reports.jsx')
  ProjectLinks = reportModule.ProjectLinks
  ReportRequests = reportModule.ReportRequests
  AssigneeReport = reportModule.AssigneeReport
  AssigneeReportList = reportModule.AssigneeReportList
  QueuedAsksContent = (await vite.ssrLoadModule('/src/QueuedAsks.jsx')).QueuedAsksContent
  const reportTime = await vite.ssrLoadModule('/src/ReportTime.jsx')
  relativeAge = reportTime.relativeAge
  watchReportTime = reportTime.watchReportTime
  ;({ TimeZoneContext, createTimeZoneFormatters } = await vite.ssrLoadModule('/src/timeZone.js'))
})
after(() => vite?.close())

test('Ongoing fits history against the resting row during a refresh animation', async t => {
  const { fitHistory } = await vite.ssrLoadModule('/src/ReportTasks.jsx')
  t.after(() => {
    delete globalThis.window
    delete globalThis.document
  })
  globalThis.window = { innerHeight: 904, scrollY: 100 }
  globalThis.document = { activeElement: null }
  const done = { offsetTop: 0, offsetHeight: 58, contains: () => false }
  const newest = { ...done, offsetTop: 60 }
  const ready = { offsetTop: 86, getBoundingClientRect: () => ({ top: 433 }) }
  const list = {
    querySelectorAll: () => [done, newest],
    querySelector: () => ready,
    getBoundingClientRect: () => ({ top: 337 }),
  }
  fitHistory(list)
  assert.equal(done.hidden, false)
  window.innerHeight = 900
  fitHistory(list)
  assert.equal(done.hidden, true)
  window.innerHeight = 600
  fitHistory(list)
  assert.equal(newest.hidden, false)
  done.contains = () => true
  fitHistory(list)
  assert.equal(done.hidden, false)
})

test('Ongoing waits for two spare pixels only when revealing history on resize', async t => {
  const { fitHistory } = await vite.ssrLoadModule('/src/ReportTasks.jsx')
  t.after(() => {
    delete globalThis.window
    delete globalThis.document
  })
  globalThis.window = { innerHeight: 904, scrollY: 0 }
  globalThis.document = { activeElement: null }
  const history = { offsetTop: 0, offsetHeight: 58, contains: () => false }
  const list = {
    querySelectorAll: () => [history, { ...history, offsetTop: 60 }],
    querySelector: () => ({ offsetTop: 86 }),
    getBoundingClientRect: () => ({ top: 437 }),
  }
  let held
  function fit(height, resize = false) {
    window.innerHeight = height
    held = fitHistory(list, resize, held)
    return history.hidden
  }
  assert.equal(fit(904), false)
  assert.equal(fit(900, true), true)
  assert.equal(fit(904, true), true)
  for (let i = 0; i < 3; i++) assert.equal(fit(904), true)
  assert.equal(fit(906, true), false)
  assert.equal(fit(904, true), false)
  assert.equal(fit(900, true), true)
  assert.equal(fit(904), false)
})

test('Watching places the work status and Unwatch action beside the assignee name and role', () => {
  const entry = {
    owner: 'Avery', profile: { name: 'Avery', short_role: 'Support Lead' },
    watching_person: true, task_counts: { in_progress: 1 },
  }
  const render = props => renderToStaticMarkup(React.createElement(AssigneeReport, { entry, project: 'T', ...props }))
  const watching = render({ onWatchChanged: () => {} })
  assert.match(watching, /class="report-watching-name-line"><h2>.*?Avery<\/a><span class="report-short-role"> · Support Lead<\/span><\/h2><div class="report-unwatch"><span[^>]*aria-label="Tasks in progress"[^>]*><\/span><button[^>]*aria-label="Unwatch Avery"/)
  const withoutAction = render({})
  assert.match(withoutAction, /class="dri-name-line"><h2>.*?aria-label="Tasks in progress"[^>]*><\/span><\/h2>/)
  assert.doesNotMatch(withoutAction, /aria-label="Unwatch Avery"/)
})

test('Demo Reports marks only dates before the selected board day overdue', t => {
  t.mock.method(Date, 'now', () => Date.parse('2026-11-22T07:30:00Z'))
  const entry = {
    owner: 'Avery', tasks: [], pending_reports: [],
    goals: [
      { kind: 'original', summary: 'Past deadline', deadline: '2026-11-20' },
      { kind: 'milestone', summary: 'Due today in Pacific time', deadline: '2026-11-21' },
      { kind: 'milestone', summary: 'Upcoming in Pacific time', deadline: '2026-11-22' },
    ],
  }
  const render = zone => renderToStaticMarkup(React.createElement(
    TimeZoneContext.Provider, { value: createTimeZoneFormatters(zone) },
    React.createElement(AssigneeReport, { entry, project: 'T', publicPreview: true }),
  ))
  const pacific = render('America/Los_Angeles')
  assert.equal((pacific.match(/<strong>Overdue<\/strong>/g) || []).length, 1)
  assert.match(pacific, /goal-deadline is-overdue"><time dateTime="2026-11-20">Due Nov 20, 2026<\/time>/)
  const utc = render('UTC')
  assert.equal((utc.match(/<strong>Overdue<\/strong>/g) || []).length, 2)
  assert.match(utc, /goal-deadline is-overdue"><time dateTime="2026-11-21">Due Nov 21, 2026<\/time>/)
  assert.match(utc, /goal-deadline"><time dateTime="2026-11-22">Due Nov 22, 2026<\/time>/)
})

test('Reports start the goal metadata row with health, then deadline or latest completed Review', () => {
  const at = '2026-11-18T21:00:00Z'
  const assessment = { status: 'at_risk', at, event_id: 61 }
  const goals = [
    { goal_id: 1, state: 'open', kind: 'standing', summary: 'Keep weekly exports accurate', health_status: 'on_track',
      assessment: { ...assessment, status: 'on_track', event_id: 62, source: 'on_demand' },
      latest_review: { at: '2026-11-17T21:00:00Z', event_id: 60 } },
    { goal_id: 2, state: 'open', kind: 'milestone', summary: 'Finish the monthly export', health_status: 'overdue',
      deadline: '2026-11-21', assessment },
    { goal_id: 3, state: 'open', kind: 'milestone', summary: 'Review the new export', health_status: 'unassessed', deadline: '2099-11-30' },
  ]
  const html = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: createTimeZoneFormatters('UTC') },
    React.createElement(AssigneeReport, { entry: { owner: 'Avery', goals }, project: 'T' })))
  const assessedGoal = html.match(/<li class="goal-summary-row">.*?<\/li>/g)?.find(row => row.includes('Keep weekly exports accurate'))
  assert.match(assessedGoal, /class="goal-row-title"[^>]*>Keep weekly exports accurate<\/a>.*?<strong data-status="on_track">On track<\/strong><span>Standing goal<\/span>/)
  assert.match(assessedGoal, /href="#event-60-log"[^>]*>Reviewed <time[^>]*>Nov 17, 2026/)
  assert.match(html, /Finish the monthly export<\/a>.*?<strong data-status="overdue">Overdue<\/strong><span><time dateTime="2026-11-21">Due Nov 21, 2026<\/time>/)
  assert.match(html, /Review the new export<\/a>.*?<strong data-status="unassessed">Not assessed<\/strong><span><time dateTime="2099-11-30">Due Nov 30, 2099<\/time>/)
  assert.equal((html.match(/Overdue/g) || []).length, 1)
  assert.equal((html.match(/Reviewed <time/g) || []).length, 1)
  assert.doesNotMatch(assessedGoal, /Assessed <time|#event-6[12]-log/)
  assert.match(html, /href="#event-61-log"[^>]*>Assessed <time/)
  const preview = renderToStaticMarkup(React.createElement(AssigneeReport, {
    entry: { owner: 'Avery', goals }, project: 'T', publicPreview: true,
  }))
  assert.match(preview, /Keep weekly exports accurate<\/span><div class="report-goal-health"><span class="report-goal-kind">Standing goal<\/span><\/div>/)
  assert.match(preview, /Finish the monthly export<\/span><div class="report-goal-health">.*?<time dateTime="2026-11-21">Due Nov 21, 2026<\/time>/)

  const canonical = renderToStaticMarkup(React.createElement(
    TimeZoneContext.Provider, { value: createTimeZoneFormatters('America/Los_Angeles') },
    React.createElement(AssigneeReport, { entry: { owner: 'Avery', goals: [
      { ...goals[1], state: 'open', ticket: 'T-12',
        latest_review: { at: '2026-11-21T03:00:00Z', event_id: 63 } },
    ] }, project: 'T' }),
  ))
  assert.match(canonical, /<time dateTime="2026-11-21">Due Nov 21, 2026<\/time>/)
  assert.match(canonical, /href="#event-63-log"[^>]*>Reviewed <time[^>]*>Nov 20, 2026<\/time>/)
})

test('Live Reports displays Pending Done once and the demo keeps its date status', t => {
  t.mock.method(Date, 'now', () => Date.parse('2026-11-22T18:00:00Z'))
  const goal = { goal_id: 1, state: 'open', kind: 'milestone', summary: 'Review the finished export', deadline: '2026-11-21' }
  const render = (savedGoal, publicPreview) => renderToStaticMarkup(React.createElement(AssigneeReport, {
    entry: { owner: 'Avery', goals: [savedGoal] }, project: 'T', publicPreview,
  }))
  const pendingDone = { ...goal, health_status: 'pending_done' }
  const live = render(pendingDone)
  assert.match(live, /data-status="pending_done">Pending Done<\/strong><span><time dateTime="2026-11-21">Due Nov 21, 2026<\/time>/)
  assert.equal((live.match(/Pending Done/g) || []).length, 1)
  assert.doesNotMatch(live, /Overdue|No review assessment/)
  const demo = render(pendingDone, true)
  assert.match(demo, /<time dateTime="2026-11-21">Due Nov 21, 2026<\/time><strong>Overdue<\/strong>/)
  assert.doesNotMatch(demo, /Pending Done|still needs to review/)
})

test('Live Reports show a stopped Goal’s state and retain its deadline', t => {
  t.mock.method(Date, 'now', () => Date.parse('2030-04-03T17:00:00Z'))
  const goals = [
    { goal_id: 1, state: 'stopped', kind: 'milestone', summary: 'Stopped export review', health_status: null,
      deadline: '2030-04-02' },
  ]
  const html = renderToStaticMarkup(React.createElement(AssigneeReport, { entry: { owner: 'Avery', goals }, project: 'T' }))
  assert.match(html, /Stopped export review.*?<strong data-status="stopped">Stopped<\/strong><span><time dateTime="2030-04-02">/)
  assert.doesNotMatch(html, /Overdue|At risk|#event-63-log/)
})

test('Reports lead with progress and link to goals, outcomes and exact activity times', t => {
  const at = '2026-11-20T21:00:00Z'
  const stepAt = '2026-11-21T05:40:00Z'
  const activityAt = '2026-11-21T06:55:00Z'
  const reportedAt = '2026-11-21T06:50:00Z'
  t.mock.method(Date, 'now', () => Date.parse('2026-11-21T06:56:00Z'))
  const unblock = 'Nora approves the signed release packet.\nThe post-restart service health check must be green.'
  const step = 'Compare the final two rows before publishing.'
  const multiline = 'Confirm the duplicate rows against the intake record.\nThen send the signed count to Nora.'
  const longer = 'Compare the checksum of the newly exported settlement file with the digest in the signed intake record, then attach the verification receipt before the release owner can approve it.'
  const release = 'The package checks passed, and the receipts are attached.\n\nDo not deploy until Nora approves the signed proof and the service health check is green.'
  const links = [{ label: 'Original receipt', url: 'https://example.test/receipt' }]
  const entry = {
    owner: 'Avery',
    last_activity: { id: 35, at: activityAt },
    goals: [
      { goal_id: 1, state: 'open', kind: 'standing', summary: 'Make reports clear.' },
      { goal_id: 2, state: 'open', kind: 'milestone', summary: 'Verify the export.', ticket: 'COURSE-20' },
    ],
    tasks: [
      {
        id: 11, key: 'COURSE-11', title: 'Import a sample', at, state: 'waiting', waiting_on: 'Nora',
        note: unblock, summary_label: 'Unblock condition', event_id: 31, links,
      },
      {
        id: 12, title: 'Prepare the rollout', at, state: 'in_progress', action: 'update',
        note: `Prepare the rollout. ${release}`, summary_label: 'Current step',
        checklist_completed: 1, checklist_total: 2, event_id: 32, links,
      },
      {
        id: 14, title: 'Compare the export', at: stepAt, last_activity_at: activityAt,
        state: 'in_progress', goal_kind: 'standing', action: 'update', note: step, summary_label: 'Current step', event_id: 35, links,
      },
      {
        id: 15, title: 'Verify the signed count', at, state: 'in_progress', action: 'update',
        note: multiline, summary_label: 'Current step', event_id: 36, links,
      },
      {
        id: 16, title: 'Verify settlement checksum', at, state: 'in_progress', action: 'update',
        note: longer, summary_label: 'Current step', event_id: 37, links,
      },
    ],
    task_count: 5,
    task_counts: { human_review: 0, waiting: 1, in_progress: 4, ready: 27 },
    recent_outcomes: [
      {
        id: 33, task_id: 13, task_key: 'COURSE-13', task_title: 'Choose the export format', at, actor: 'Sam',
        action: 'decide', label: 'Decision recorded', context: { choice: 'CSV' },
        note: 'Full decision record from the original author.', links,
      },
    ],
    report_count: 1,
    pending_reports: [
      {
        run_id: 3, task_id: 12, task_title: 'Prepare the rollout', reported_at: reportedAt,
        worker: 'Blake', result: 'blocked', event_id: 34,
        report: 'Full worker report from the original author.', links,
      },
    ],
  }
  const zone = createTimeZoneFormatters('America/Los_Angeles')
  const html = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: zone },
    React.createElement(AssigneeReport, { entry, project: 'COURSE' })))
  const primary = html.replaceAll(/<details\b[^>]*>[\s\S]*?<\/details>/g, '')

  assert.match(primary, /href="#task-COURSE-11"[^>]*>.*Import a sample/)
  assert.match(primary, /href="#task-COURSE-13"[^>]*>.*Choose the export format/)
  assert.match(primary, /Wait note <strong>Nora<\/strong>/)
  assert.ok(primary.includes(unblock))
  assert.ok(primary.includes(release.replace('\n\n', '<br/>')))
  assert.ok(primary.includes(step))
  assert.ok(!primary.includes(multiline))
  assert.ok(!primary.includes(longer))
  assert.match(primary, /4 in progress · 1 waiting/)
  assert.match(primary, /href="#dri=Avery&amp;project=COURSE"[^>]+>\+2 more tasks<\/a>/)
  const exact = zone.formatTimestamp(activityAt)
  assert.ok(primary.includes(`href="#event-35-log" aria-label="Last activity, ${exact}"><time dateTime="${activityAt}" title="${exact}">1m ago<span class="relative-time-accessible"> (${exact})</span></time>`))
  assert.ok(!primary.includes(stepAt))
  assert.match(primary, /<a[^>]+class="task-checklist"[^>]+aria-label="Checklist for T-12, 1 of 2 complete"/)
  assert.doesNotMatch(primary, /aria-label="Display current work for Avery"/)
  assert.match(primary, /aria-label="Decision recorded"/)
  assert.match(primary, /Choose the export format<\/a> · CSV/)
  assert.match(primary, /href="#event-33-log" aria-label="Open outcome for COURSE-13,/)
  assert.match(primary, /<time datetime="2026-11-20T21:00:00Z"/i)
  assert.match(primary, /href="#dri=Avery&amp;section=ready-title&amp;project=COURSE">Ready <strong>27<\/strong>/)
  assert.match(primary, /class="report-work-status"><span class="status waiting">Waiting<\/span>/)
  assert.match(primary, /class="report-work-status"><span class="status in_progress">In progress<\/span>/)
  assert.equal((primary.match(/class="status in_progress/g) || []).length, 2)
  assert.doesNotMatch(primary, /human_review-title|waiting-title|now-title|example\.test|Current step|Unblock condition/)
  assert.doesNotMatch(html, /Full decision record|Update and evidence for COURSE-11/)
  assert.doesNotMatch(html, /pending-reports|Worker reports to review|Full worker report|#event-34-log/)
  assert.equal(html.split(unblock).length, 2)
  assert.equal(html.split(release.replace('\n\n', '<br/>')).length, 2)
  assert.equal(html.split(step).length, 2)
  assert.doesNotMatch(html, /Current work<\/h3>/)
  assert.match(html, /aria-label="Current work for Avery"[\s\S]*?<div class="report-owner-section report-goals-panel">.*?<h3>Goals<\/h3>/s)
  assert.match(html, /href="#reports\?view=goals&amp;project=COURSE&amp;agent=Avery">View goals<\/a>/)
  assert.match(html, /href="#task-COURSE-20\?view=goal&amp;project=COURSE&amp;agent=Avery"[^>]*>Verify the export\./)
  assert.match(html, /href="#reports\?view=goals&amp;project=COURSE&amp;agent=Avery&amp;goal=1"[^>]*>Make reports clear\./)
})

test('All projects uses combined status counts and opens owner detail in the same scope', () => {
  const render = (overrides = {}, options = {}) => renderToStaticMarkup(React.createElement(AssigneeReport, {
    entry: {
      owner: 'Avery', profile: { kind: 'agent' }, tasks: [], task_count: 5, projects: ['T', 'COURSE'],
      project_unfinished_counts: { T: 3, COURSE: 4 },
      task_counts: { ready: 4, human_review: 2, in_progress: 1, waiting: 0 },
      ...overrides,
    },
    projectNames: new Map([['T', 'Taskboard'], ['COURSE', 'Course']]),
    ...options,
  }))
  for (const html of [render(), render({ projects: ['T'] }), render({ watching_person: true }, {
    reportFilters: { view: 'watching', hide_requests: true },
  })]) {
    assert.match(html, /href="#dri=Avery&amp;scope=all"[^>]+>\+5 more tasks<\/a>/)
    assert.match(html, /href="#dri=Avery&amp;section=ready-title&amp;scope=all">Ready <strong>4<\/strong>/)
    assert.match(html, /href="#dri=Avery&amp;section=human_review-title&amp;scope=all">Needs a decision <strong>2<\/strong>/)
    assert.match(html, /href="#scope=all&amp;section=queue-heading&amp;owner=Avery">All tasks<\/a>/)
    assert.doesNotMatch(html, /unfinished=true|current_work=all|Taskboard \(3\)|Course \(4\)/)
    assert.equal(html.match(/section=ready-title/g).length, 1)
  }
  assert.doesNotMatch(render({ watching_person: false }), /class="owner-links"/)
  assert.doesNotMatch(render({}, { publicPreview: true }), /href="#dri=|queue-heading|more tasks/)
})

test('Summary ranks three goals and places both overflow links after Goals and Recent outcomes', () => {
  const milestone = (goal_id, summary, deadline) => ({ goal_id, state: 'open', kind: 'milestone', summary, deadline })
  const goals = [
    milestone(1, 'Later goal', '2099-09-01'), milestone(2, 'First deadline tie', '2099-01-01'),
    { goal_id: 3, state: 'open', kind: 'standing', summary: 'Standing goal example' },
    milestone(4, 'Second deadline tie', '2099-01-01'), milestone(5, 'Farthest goal', '2099-12-02'),
  ]
  const render = (entry, options) => renderToStaticMarkup(React.createElement(AssigneeReport, {
    entry: { owner: 'Avery', tasks: [], task_count: 4, projects: ['T'], ...entry },
    projectNames: new Map([['T', 'Taskboard']]), ...options,
  }))
  const html = render({ goals }, { reportFilters: { view: 'watching' } })
  assert.match(html, /report-goals-panel.*?class="owner-links">.*?\+4 more tasks<\/a>.*?scope=all&amp;agent=Avery&amp;from=watching"[^>]*>\+2 more goals<\/a>.*?All tasks<\/a>/s)
  assert.match(html, /Standing goal example.*First deadline tie.*Second deadline tie/s)
  assert.match(html, /Standing goal example<\/a>.*?<div class="goal-list-meta goal-row-meta"><span>Standing goal<\/span>/)
  assert.doesNotMatch(html, /Later goal|Farthest goal/)
  assert.doesNotMatch(render({ goals: goals.slice(0, 3), task_count: 0 }), /more (goals?|tasks?)/)

  const outcome = { id: 10, action: 'done', task_id: 11, task_key: 'T-11', task_title: 'Result', at: '2026-11-25T23:00:00Z' }
  const pending = { run_id: 3, task_id: 11, task_title: 'Result', reported_at: outcome.at, worker: 'Blake', result: 'blocked' }
  assert.match(render({ goals, recent_outcomes: [outcome], pending_reports: [pending] }),
    /report-goals-panel.*?<h3>Recent outcomes<\/h3>.*?class="owner-links"/s)
  assert.match(render({ recent_outcomes: [outcome] }), /<h3>Recent outcomes<\/h3>.*?class="owner-links"/s)
  assert.equal(render({ pending_reports: [pending] }), render({}))
  assert.match(render({}), /class="owner-links">.*?<\/div><\/li>$/s)
  assert.match(render({ goals }, { projectNames: undefined, project: 'T' }), /project=T&amp;agent=Avery&amp;from=active/)
})

test('Reports leave legacy receipts and preceding narratives on the ticket while showing authored actions', () => {
  const links = [{ label: 'Original proof', url: 'https://example.test/proof' }]
  const receipt = `Review exact 4-file ${'ab'.repeat(32)} in /fixtures/taskboard/release-candidate. The TLS probe reused the original browser and agent CLI sessions across two actual service processes, with no new login. The fixture test suite passed. Absolute expiry, logout, audience scope and private file modes are covered.`
  const narrative = 'The fixture and recorded restart validation are complete.'
  const next = 'Confirm session persistence.\n\nDo not deploy until the health check is green.'
  const details = 'Private file modes and logout validation are documented here.'
  const tasks = [
    { id: 40, title: 'Review durable sessions', state: 'waiting', waiting_on: 'Morgan',
      note: receipt, summary_label: 'Unblock condition', event_id: 140, links },
    { id: 41, title: 'Confirm session persistence', state: 'in_progress',
      note: `${narrative}\n\nNext:\n${next}`, summary_label: 'Current step', event_id: 141, links },
    { id: 42, title: 'Verify the signed proof', state: 'in_progress',
      note: 'Check the signed proof.', context: { activity_details: details },
      summary_label: 'Current step', event_id: 142, links },
  ]
  const entry = { owner: 'Avery', tasks, task_count: tasks.length, pending_reports: [], report_count: 0 }
  const html = renderToStaticMarkup(React.createElement(AssigneeReport, { entry, project: 'COURSE' }))
  const primary = html.replaceAll(/<details\b[^>]*>[\s\S]*?<\/details>/g, '')
  assert.match(primary, /Wait note <strong>Morgan<\/strong>/)
  assert.doesNotMatch(primary, /Review exact|release-candidate|Original proof/)
  assert.doesNotMatch(primary, /<strong>Next step<\/strong>/)
  assert.ok(primary.includes(next.replace('\n\n', '<br/>')))
  assert.ok(primary.includes('Check the signed proof.'))
  assert.equal(html.split(next.replace('\n\n', '<br/>')).length, 2)
  for (const text of [receipt, narrative, details]) {
    assert.ok(!html.includes(text))
  }
  for (const id of [40, 41, 42]) assert.match(html, new RegExp(`href="#task-${id}"`))
  assert.doesNotMatch(html, /https:\/\/example\.test\/proof/)
})

test('Reports omits the subagent run count', () => {
  const counts = { recorded: 3, running: 1, running_reviews: 1, launched: 1, launched_reviews: 2 }
  const entry = { owner: 'Avery', tasks: [], task_count: 0, pending_reports: [], report_count: 0, worker_counts: counts }
  const reports = renderToStaticMarkup(React.createElement(AssigneeReport, { entry }))
  assert.doesNotMatch(reports, /Subagent runs|2 running|3 started/)
  assert.doesNotMatch(reports, /aria-label="Tasks in progress"/)
})

test('Reports shows the green work marker when in-progress tickets are outside the visible slice', () => {
  const entry = {
    owner: 'Avery', tasks: [], task_count: 1, task_counts: { in_progress: 1 },
    pending_reports: [], report_count: 0,
  }
  const html = renderToStaticMarkup(React.createElement(AssigneeReport, { entry }))
  assert.match(html, /role="img" aria-label="Tasks in progress"/)
})

test('the public Summary renders captured next steps and blocker references without private links', () => {
  const tasks = [
    { id: 1, key: 'T-1', title: 'Read the signed count', state: 'in_progress',
      note: 'Compare the two totals.', summary_label: 'Next step' },
    { id: 2, key: 'T-2', title: 'Publish the result', state: 'waiting',
      note: 'Wait for the signed count.', summary_label: 'Unblock condition',
      blockers: { tickets: [{ id: 1, state: 'in_progress' }, { id: 3, state: 'waiting' }] },
      details: 'Private evidence', event_id: 8, links: [{ label: 'Proof', url: 'https://example.test/private' }] },
  ]
  const entry = { owner: 'Avery', tasks, task_count: tasks.length }
  const html = renderToStaticMarkup(React.createElement(AssigneeReport, { entry, publicPreview: true }))
  assert.match(html, /role="img" aria-label="Tasks in progress"/)
  assert.match(html, /<strong>Next step<\/strong><div class="task-row-note summary-next-step">Compare the two totals\.<\/div>/)
  assert.match(html, /Blocked by <strong>T-1<\/strong> \(In progress\) → <strong>T-3<\/strong> \(Waiting\)/)
  assert.match(html, /<strong>Unblock condition<\/strong><div class="task-row-note summary-next-step">Wait for the signed count\.<\/div>/)
  assert.doesNotMatch(html, /example\.test|#event-|#task-|Private evidence/)
})

test('the public Summary renders captured asks and ages without a live service', t => {
  t.mock.method(Date, 'now', () => Date.parse('2026-11-21T05:09:00Z'))
  const at = '2026-11-21T05:00:00Z'
  const later = '2026-11-21T05:04:00Z'
  const waits = [{ id: 'ask-1', task_id: 1, task_key: 'T-1', task_title: 'Check the sample', requester: 'Avery', recipient: 'Blake',
    public_url: 'https://example.test/sample', at }]
  const responses = [{ id: 'response-1', task_id: 2, task_key: 'T-2', task_title: 'Review the result', responder: 'Blake', recipient: 'Avery', at: later }]
  const html = renderToStaticMarkup(React.createElement(QueuedAsksContent, { snapshot: { reviews: [], waits, responses } }))
  assert.doesNotMatch(html, /Peer Asks display|Verbose|<details/)
  assert.match(html, /href="https:\/\/example.test\/sample"[^>]*>Check the sample<\/a>[\s\S]*Waiting[\s\S]*Blake/)
  assert.match(html, /request-terminal[\s\S]*Review the result[\s\S]*Done/)
  assert.match(html, /Response from Blake to Avery[\s\S]*Avery<\/span>[\s\S]*lucide-arrow-left[\s\S]*Blake<\/span>/)
  assert.match(html, /Request from Avery to Blake[\s\S]*Avery<\/span>[\s\S]*lucide-arrow-right[\s\S]*Blake<\/span>/)
  assert.match(html, /Check the sample<\/a>[\s\S]*<time dateTime="2026-11-21T05:00:00Z" title="[^"]+">9m ago/)
  assert.match(html, /Review the result[\s\S]*<time dateTime="2026-11-21T05:04:00Z" title="[^"]+">5m ago/)
  assert.equal((html.match(/aria-label="Requests"/g) || []).length, 1)
  assert.doesNotMatch(html, /href="#(?:task|event)-|<summary|Loading|Load more/)
  assert.equal(renderToStaticMarkup(React.createElement(QueuedAsksContent, { snapshot: { reviews: [], waits: [], responses: [] } })), '')
})

test('one visible clock updates ages and resumes with the current time after hiding', t => {
  const at = '2026-11-21T06:55:00Z'
  const globals = { document: globalThis.document, window: globalThis.window }
  let now = Date.parse(at) + 45_000
  let tick
  const ages = []
  t.mock.method(Date, 'now', () => now)
  const document = Object.assign(new EventTarget(), { visibilityState: 'visible' })
  globalThis.document = document
  globalThis.window = {
    setInterval(callback, delay) {
      assert.equal(tick, undefined)
      assert.equal(delay, 15_000)
      tick = callback
      return 1
    },
    clearInterval(id) { if (id === 1) tick = undefined },
  }
  const stop = watchReportTime(time => ages.push(relativeAge(at, time)))
  try {
    now += 15_000
    tick()
    assert.deepEqual(ages, ['just now', '1m ago'])
    document.visibilityState = 'hidden'
    document.dispatchEvent(new Event('visibilitychange'))
    assert.equal(tick, undefined)
    now += 60_000
    document.visibilityState = 'visible'
    document.dispatchEvent(new Event('visibilitychange'))
    assert.deepEqual(ages, ['just now', '1m ago', '2m ago'])
  } finally {
    stop()
    Object.assign(globalThis, globals)
  }
  assert.equal(tick, undefined)
})

test('Team leads with active work and shows secondary work without a disclosure', () => {
  const entries = [
    { owner: 'Avery', tasks: [{ id: 1, title: 'Check the files', state: 'waiting' }] },
    { owner: 'Blake', tasks: [{ id: 2, title: 'Export the data', state: 'ready' },
      { id: 3, title: 'Verify totals', state: 'in_progress' }] },
  ]
  const html = renderToStaticMarkup(React.createElement(AssigneeReportList, { compact: true, entries, project: 'T' }))
  assert.match(html, /Blake.*Verify totals.*<div class="team-details">.*Export the data.*Avery.*Check the files/)
  assert.equal(html.match(/href="#task-3"/g)?.length, 1)
  assert.doesNotMatch(html, /<details|aria-expanded=/)
  assert.equal(entries[0].owner, 'Avery')
})

test('Reports has no Team asks panel before the first response', () => {
  const html = renderToStaticMarkup(React.createElement(ReportRequests, {
    project: 'T', page: { data: { items: [] } }, teamAsks: true, revision: 0,
  }))
  assert.doesNotMatch(html, /reports-team-asks-title|View team asks/)
})

test('the trimmed Team keeps work and history links without repeating outcome rows', () => {
  const entries = [{ owner: 'Avery', tasks: [{ id: 1, title: 'Verify totals', state: 'in_progress' }],
    goals: [{ goal_id: 1, state: 'open', kind: 'standing', summary: 'Review the totals' }],
    recent_outcomes: [{ task_id: 2, task_title: 'Finished export', id: 3, at: '2026-12-13T07:00:00Z' }] }]
  const html = renderToStaticMarkup(React.createElement(AssigneeReportList, { entries, trimmed: true, project: 'T' }))
  assert.match(html, /Verify totals.*All outcomes.*All tasks/)
  assert.match(html, /View goals.*Review the totals/s)
  assert.doesNotMatch(html, /Recent outcomes|Finished export/)
})

test('Reports footer shows configured destinations only', () => {
  const render = props => renderToStaticMarkup(React.createElement(ProjectLinks, props))
  const links = ['github', 'raft', 'stamp', 'unknown'].map(kind => ({ kind, url: 'https://example.org/' + kind }))
  const scoped = render({ links })
  assert.doesNotMatch(scoped, /#board/)
  for (const link of links.slice(0, 3)) assert.ok(scoped.includes(link.url))
  assert.doesNotMatch(scoped, /unknown/)
  assert.equal(render({}), '')
})
