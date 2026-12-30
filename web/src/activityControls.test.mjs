import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { queryPath, request as boardRequest } from './data.js'

const require = createRequire(import.meta.url)
const fixture = { resources: {}, pages: {}, state: [], queryPath }
globalThis[Symbol.for('tasks.activityControls.fixture')] = fixture
const fixtureLookup = "globalThis[Symbol.for('tasks.activityControls.fixture')]"

let WorkLog
let WorkQueue
let TaskDetail
let KnowledgeRecordTools
let RecordActivity
let DecisionForm
let LinkedDecision
let TaskClosure
let TaskDetailsEdit
let TaskOwnership
let TaskTransition
let TaskActivityUpdate
let TransitionFeedback
let useTransitionRequest
let TaskProjectMove
let TaskTags
let ReminderDate
let PendingReports
let Reports
let ReportingLines
let ReportRequests
let AssigneePage
let assigneeReportSections
let EventRow
let progressionRows
let AssigneeAvatar
let OutcomeRow
let Outcomes
let DiagnosticsSettings
let TeamBriefing
let TimeZoneContext
let createTimeZoneFormatters
let Notifications
let AgentManagement
let Goals
let GoalOccurrences
let DriGoal
let DriMilestones
let GoalForm
let TaskRow
let AttentionRequests
let InboxReceiptActions, QuestionInboxReads, InboxPreviewEnabled
let actionableInboxPath
let inboxItemHref
let readAskInboxPass
let askInboxReturnHref
let SentAttentionRequests
let Stats
let QueuedAsks
let MyActivity
let Knowledge
let KnowledgeStageReview
let StageKnowledgeForm
let StagedWork
let knowledgeListHref
let signInHref
let RecordHistory
let TicketDetailNavigation
let ticketDetailHref
let AgentPromptSettings
before(async () => {
  const result = await build({
    stdin: {
      contents: `
        export { WorkLog, WorkQueue, EventRow, progressionRows, TaskDetail, RecordActivity, KnowledgeRecordTools } from './Work.jsx'
        export { default as DecisionForm, LinkedDecision } from './DecisionForm.jsx'
        export { default as TaskClosure } from './TaskClosure.jsx'
        export { default as TaskDetailsEdit } from './TaskDetailsEdit.jsx'
        export { default as TaskOwnership } from './TaskOwnership.jsx'
        export { default as TaskTransition } from './TaskTransition.jsx'
        export { default as TaskActivityUpdate } from './TaskActivityUpdate.jsx'
        export { default as TransitionFeedback, useTransitionRequest } from './TransitionFeedback.jsx'
        export { default as TaskProjectMove } from './TaskProjectMove.jsx'
        export { default as TaskTags } from './TaskTags.jsx'
        export { default as ReminderDate } from './ReminderDate.jsx'
        export { ReportingLines } from './ReportingLines.jsx'
        export { default as Reports, ReportRequests, PendingReports } from './Reports.jsx'
        export { default as AssigneePage, assigneeReportSections } from './AssigneePage.jsx'
        export { default as DiagnosticsSettings } from './DiagnosticsSettings.jsx'
        export { default as TeamBriefing } from './TeamBriefing.jsx'
        export { OutcomeRow, Outcomes } from './Overview.jsx'
        export { TimeZoneContext, createTimeZoneFormatters } from './timeZone.js'
        export { default as AgentManagement } from './AgentManagement.jsx'
        export { default as Notifications } from './Notifications.jsx'
        export { default as Goals } from './Goals.jsx'
        export { default as GoalOccurrences } from './GoalOccurrences.jsx'
        export { default as DriGoal, DriMilestones, GoalForm } from './DriGoal.jsx'
        export { TaskRow } from './WorkRow.jsx'
        export { default as AttentionRequests } from './AttentionRequests.jsx'
        export { InboxPreviewEnabled } from './InboxPreview.jsx'
        export { default as InboxReceiptActions, QuestionInboxReads, actionableInboxPath, inboxItemHref, readAskInboxPass, askInboxReturnHref } from './InboxReceiptActions.jsx'
        export { default as SentAttentionRequests } from './SentAttentionRequests.jsx'
        export { default as Stats } from './Stats.jsx'
        export { default as QueuedAsks } from './QueuedAsks.jsx'
        export { default as MyActivity } from './MyActivity.jsx'
        export { default as Knowledge, knowledgeListHref, StageKnowledgeForm, StagedWork } from './Knowledge.jsx'
        export { KnowledgeStageReview } from './KnowledgeMaintenance.jsx'
        export { signInHref, AssigneeAvatar } from './shared.jsx'
        export { default as RecordHistory } from './RecordHistory.jsx'
        export { default as TicketDetailNavigation, ticketDetailHref } from './TicketDetailNavigation.jsx'
        export { AgentPromptSettings } from './FieldGuidanceSettings.jsx'
      `,
      resolveDir: fileURLToPath(new URL('.', import.meta.url)),
    },
    bundle: true,
    format: 'cjs',
    platform: 'node',
    external: ['@radix-ui/react-toggle-group', 'lucide-react', './mermaidRenderer.js'],
    loader: { '.css': 'empty' },
    write: false,
    plugins: [{
      name: 'activity-controls-fixture',
      setup(plugin) {
        plugin.onResolve({ filter: /^\.\/AnswerCelebrations\.jsx$/ }, () => ({
          path: 'answer-celebrations', namespace: 'celebration-fixture',
        }))
        plugin.onLoad({ filter: /.*/, namespace: 'celebration-fixture' }, () => ({
          contents: 'export function useAnswerCelebrations() { return { celebrate() {} } }',
        }))
        plugin.onResolve({ filter: /^(react|\.\/data\.js)$/ }, ({ path }) => ({
          path, namespace: 'fixture',
        }))
        plugin.onLoad({ filter: /.*/, namespace: 'fixture' }, ({ path }) => ({
          contents: path === 'react' ? `
            import { useContext as reactContext, useEffect as reactEffect, useId as reactId, useRef as reactRef } from ${JSON.stringify(require.resolve('react'))}
            export { default, cloneElement, createContext, lazy, Suspense, useLayoutEffect, useMemo, useSyncExternalStore } from ${JSON.stringify(require.resolve('react'))}
            export function useContext(context) { return ${fixtureLookup}.directContext ?? reactContext(context) }
            export function useCallback(callback) { return callback }
            export function useId() { return ${fixtureLookup}.directIds?.shift() ?? reactId() }
            export function useEffect(effect, deps) {
              const capture = ${fixtureLookup}.captureEffect
              if (capture) capture(effect)
              else reactEffect(effect, deps)
            }
            export function useRef(initial) {
              const refs = ${fixtureLookup}.refs
              return refs ? refs.shift() : reactRef(initial)
            }
            export function useState(initial) {
              const fixture = ${fixtureLookup}
              return [fixture.state.length ? fixture.state.shift() : initial, value => fixture.onSetState?.(value)]
            }
          ` : `
            export function useResource(path) {
              const fixture = ${fixtureLookup}
              fixture.resourceReads?.push(path)
              return fixture.resources[path] || {}
            }
            export function useLoadedPages(path, filters, _revision, options) {
              const page = ${fixtureLookup}.pages[path]
              return typeof page === 'function' ? page(filters, options) : page || { data: options?.firstPage }
            }
            export const queryPath = (path, params) => ${fixtureLookup}.queryPath(path, params)
            export function request(...args) {
              const send = ${fixtureLookup}.request
              if (!send) throw new Error('Unexpected request')
              return send(...args)
            }
          `,
        }))
        plugin.onResolve({ filter: /node_modules\/react\/index\.js$/ }, ({ path }) => ({ path, external: true }))
      },
    }],
  })
  const module = { exports: {} }
  new Function('require', 'module', result.outputFiles[0].text)(require, module)
  ;({
    WorkLog, WorkQueue, TaskDetail, RecordActivity, DecisionForm, LinkedDecision, TaskClosure, TaskDetailsEdit, TaskOwnership, TaskProjectMove, TaskTags,
    TaskTransition, TaskActivityUpdate, TransitionFeedback, useTransitionRequest,
    ReminderDate, PendingReports, Reports, ReportingLines, ReportRequests, AssigneePage, assigneeReportSections, EventRow, progressionRows, OutcomeRow, Outcomes, TeamBriefing, DiagnosticsSettings,
    TimeZoneContext, createTimeZoneFormatters,
    Notifications, AgentManagement, Goals, GoalOccurrences, DriGoal, DriMilestones, GoalForm, TaskRow, AttentionRequests, Stats, QueuedAsks, MyActivity, Knowledge,
    knowledgeListHref, StageKnowledgeForm, StagedWork, signInHref, AssigneeAvatar, RecordHistory, AgentPromptSettings, SentAttentionRequests, InboxPreviewEnabled, InboxReceiptActions, QuestionInboxReads, actionableInboxPath, inboxItemHref, readAskInboxPass, askInboxReturnHref,
    TicketDetailNavigation, ticketDetailHref, KnowledgeRecordTools, KnowledgeStageReview,
  } = module.exports)
})

function directForm(tree) {
  return React.Children.toArray(tree.props.children).find(child => child.type === 'form')
}

test('form lookup selects the first direct form and leaves absent controls absent', () => {
  const nested = React.createElement('div', null, React.createElement('form'))
  const parent = (...children) => React.createElement('section', null, ...children)
  assert.equal(directForm(parent(nested)), undefined)
  const first = React.createElement('form', { id: 'first' })
  const second = React.createElement('form', { id: 'second' })
  assert.equal(directForm(parent(nested, first, second)).props.id, 'first')
})

test('Knowledge areas show configured project names and preserve their index links', () => {
  const path = '/knowledge/areas'
  const areas = [
    { project: 'T', path: 'Knowledge workflows', index: 'T-1323', available: true },
    { project: 'SRE', path: 'Access', index: 'SRE-17', available: true },
  ]
  fixture.resources[path] = { data: { areas } }
  fixture.resources[path + '?tree=true'] = { data: { areas, entry_counts: [
    { project: 'T', path: 'Knowledge workflows', count: 2 },
    { project: 'T', path: null, count: 1 },
  ] } }
  try {
    const props = {
      session: {}, verified: true, search: '',
      projects: [{ prefix: 'T', title: 'Taskboard' }],
    }
    const view = renderToStaticMarkup(React.createElement(Knowledge, { ...props, entry: 'T-1323' }))
    assert.match(view, /<section aria-label="Taskboard"><h3>Taskboard<\/h3>/)
    assert.match(view, /<section aria-label="SRE"><h3>SRE<\/h3>/)
    assert.match(view, /<summary>Knowledge workflows<span class="knowledge-folder-count"> \(2\)<\/span><\/summary>/)
    assert.match(view, /href="#knowledge\?scope=all&amp;entry=T-1323" aria-current="page"[^>]*>.*?<span>Index · Knowledge workflows<\/span>/)
    assert.match(view, /<summary>Access<span class="knowledge-folder-count"> \(0\)<\/span><\/summary>/)
    assert.match(view, /<summary>Unfiled<span class="knowledge-folder-count"> \(1\)<\/span><\/summary>/)
    const publicView = renderToStaticMarkup(React.createElement(Knowledge, {
      ...props, entry: 'T-1323', verified: false, publicRead: true,
    }))
    const areaNavigation = /<nav[^>]+aria-label="Knowledge areas">.*?<\/nav>/s
    assert.equal(publicView.match(areaNavigation)?.[0], view.match(areaNavigation)?.[0])
  } finally {
    delete fixture.resources[path]
    delete fixture.resources[path + '?tree=true']
  }
})

test('a signed knowledge folder keeps its entries when its index is unavailable', () => {
  const path = '/knowledge/areas?tree=true'
  const retained = { id: 17, key: 'OPS-17', project: 'OPS', area: 'Retired', title: 'Retained guidance' }
  fixture.resources[path] = { data: {
    areas: [],
    unavailable_areas: [{ project: 'OPS', path: 'Retired', index: null, title: null, available: false }],
    entry_counts: [{ project: 'OPS', path: 'Retired', count: 1 }],
  } }
  fixture.pages['/knowledge'] = filters => ({ data: { items: filters.entry || filters.area === 'Retired' ? [retained] : [] } })
  try {
    const view = renderToStaticMarkup(React.createElement(Knowledge, {
      session: {}, verified: true, search: '', entry: retained.key,
    }))
    assert.match(view, /<summary>Retired<span class="knowledge-folder-count"> \(1\)<\/span><\/summary>/)
    assert.match(view, /<span class="knowledge-stage-state">Index unavailable<\/span>/)
    assert.match(view, /href="#knowledge\?scope=all&amp;entry=OPS-17" aria-current="page"[^>]*>.*?<span>Retained guidance<\/span>/)
    assert.doesNotMatch(view, /ticket=(?:null|undefined)|Index under review/)
  } finally {
    delete fixture.pages['/knowledge']
    delete fixture.resources[path]
  }
})

test('Knowledge shows all accessible entries while preserving detail links and maintenance controls', () => {
  const assigned = { id: 1, key: 'OPS-1', project: 'OPS', title: 'Runbook', sources: [],
    maintenance_dri: { id: 'owner-id', name: 'River', avatar_url: '/tasks/api/v1/avatars/river' } }
  const unassigned = { id: 2, key: 'T-2', project: 'T', title: 'Guidance', sources: [], maintenance_dri: null }
  const projects = [{ prefix: 'OPS', title: 'Operations', can_manage_lifecycle: true }]
  const props = { session: {}, verified: true, projects, search: '', onChanged() {} }
  fixture.pages['/knowledge'] = filters => ({ data: { items: filters.entry
    ? [{ ...assigned, can_assign_maintenance_dri: true }]
    : filters.scope === 'assigned' ? [assigned] : [assigned, unassigned] } })
  try {
    const all = renderToStaticMarkup(React.createElement(Knowledge, props))
    assert.doesNotMatch(all, /All entries<\/button>|Assigned to me/)
    assert.doesNotMatch(all, /Knowledge prompt<\/a>/)
    assert.match(all, /Maintenance DRI <strong>River<\/strong>/)
    assert.match(all, /Maintenance DRI <strong>Unassigned<\/strong>/)
    assert.match(all, /href="#knowledge\?scope=all&amp;entry=OPS-1"[^>]*>.*?<span>Runbook<\/span>/)
    assert.match(all, /href="#knowledge\?scope=all&amp;ticket=OPS-1"[^>]*>.*?<span>OPS-1<\/span>/)
    assert.match(all, /Guidance/)
    assert.doesNotMatch(all, /Change maintenance DRI|owner-id/)
    const detail = renderToStaticMarkup(React.createElement(Knowledge, { ...props, entry: 'OPS-1' }))
    assert.match(detail, /knowledge-entry-heading"><h2>Runbook<\/h2><\/div>/)
    assert.match(detail, /Maintenance DRI <strong><span[^>]+inline-avatar[^>]*><img[^>]+src="\/tasks\/api\/v1\/avatars\/river"/)
    assert.doesNotMatch(detail, /Manage knowledge entry/)
    assert.match(detail, /<summary>Change maintenance DRI<\/summary>/)
    assert.match(detail, /Save maintenance DRI/)
    const preview = renderToStaticMarkup(React.createElement(Knowledge, { ...props, preview: true, entry: 'OPS-1' }))
    assert.doesNotMatch(preview, /Manage knowledge entry|Change maintenance DRI/)
    const writer = renderToStaticMarkup(React.createElement(Knowledge, { ...props, projects: [], entry: 'OPS-1' }))
    assert.match(writer, /Maintenance DRI <strong>.*River<\/strong>/)
    assert.doesNotMatch(writer, /Manage knowledge entry|Change maintenance DRI/)
    const publicEntry = renderToStaticMarkup(React.createElement(Knowledge, {
      ...props, verified: false, publicRead: true, entry: 'OPS-1',
    }))
    assert.match(publicEntry, /Runbook/)
    assert.match(publicEntry, /History/)
    assert.match(publicEntry, /Maintenance DRI.*River/)
    assert.doesNotMatch(publicEntry, /Assigned to me|Change maintenance DRI|Knowledge prompt/)
  } finally {
    delete fixture.pages['/knowledge']
    fixture.state = []
  }
})

test('archived Knowledge keeps its status readable without a restore control', () => {
  const entry = { id: 1, key: 'T-1', project: 'T', title: 'Runbook', sources: [],
    archived: true, can_set_archive: true, can_place: true, can_assign_maintenance_dri: true }
  const props = { session: {}, verified: true, search: 'Runbook', entry: entry.key, onChanged() {},
    projects: [{ prefix: 'T', title: 'Taskboard', can_manage_lifecycle: true }] }
  fixture.pages['/knowledge'] = { data: { items: [entry] } }
  try {
    const markup = renderToStaticMarkup(React.createElement(Knowledge, props))
    assert.match(markup, /<span>Archived<\/span>/)
    assert.doesNotMatch(markup, /Manage knowledge entry|>Unarchive<\/button>/)
  } finally {
    delete fixture.pages['/knowledge']
  }
})

test('an unfiled Knowledge entry keeps the administrator placement form without entry Edit', () => {
  const entry = { id: 1, key: 'T-1', project: 'T', title: 'Runbook', sources: [] }
  const props = { session: {}, verified: true, search: 'Runbook', entry: entry.key, onChanged() {},
    projects: [{ prefix: 'T', title: 'Taskboard', can_manage_lifecycle: true }] }
  function render(canPlace = true, overrides = {}) {
    fixture.pages['/knowledge'] = { data: { items: [{ ...entry, can_place: canPlace, ...overrides }] } }
    return renderToStaticMarkup(React.createElement(Knowledge, props))
  }
  try {
    assert.match(render(), /<summary>File in a Knowledge area<\/summary>/)
    assert.doesNotMatch(render(), /Manage knowledge entry/)
    assert.doesNotMatch(render(false), /File in a Knowledge area/)
    assert.doesNotMatch(render(true, { area_entries: [] }), /File in a Knowledge area/)
  } finally {
    delete fixture.pages['/knowledge']
    fixture.state = []
  }
})

test('Brain setup requires project administration while proposal reads remain available to writers', () => {
  const entry = { id: 3, key: 'OPS-3', project: 'OPS', title: 'Fictional guide', sources: [],
    can_place: true, can_assign_maintenance_dri: true, can_apply_stage: true, can_add_activity: true,
    can_withdraw_stage: true, can_set_archive: true, stage_entry_revision: 27,
    staged_work: [{ entry: 'OPS-3', source: 'OPS-4', staged_event_id: 31 }] }
  const task = { ...entry, record_kind: 'knowledge' }
  const ops = { prefix: 'OPS', title: 'Operations', can_create_knowledge: true, can_reconcile_knowledge: true }
  const unrelated = { prefix: 'T', title: 'Other project', can_manage_lifecycle: true }
  const props = { session: {}, verified: true, search: 'Fictional', entry: entry.key, project: 'OPS',
    RecordTools: KnowledgeRecordTools, onChanged() {} }
  function render(projects, overrides = {}) {
    return renderToStaticMarkup(React.createElement(Knowledge, { ...props, projects, ...overrides }))
  }
  const detailUrl = '/tasks/OPS-3?knowledge_support=true'
  fixture.pages['/knowledge'] = { data: { items: [entry] } }
  fixture.resources[detailUrl] = { data: { task, can_log_activity: true, can_edit_details: true } }
  try {
    const authoring = /Record Checkpoint|Withdraw proposal|Apply proposal|Apply settled proposals|>Archive<\/button>/
    const writer = render([ops, unrelated])
    assert.match(writer, /Global graph/)
    assert.match(writer, /aria-label="Graph view"/)
    assert.doesNotMatch(render([ops], { preview: true }), /Global graph|aria-label="Graph view"/)
    assert.match(writer, /Review proposal from OPS-4/)
    assert.doesNotMatch(writer, /Manage Knowledge|Manage knowledge entry|New knowledge entry|Change maintenance DRI|File in a Knowledge area/)
    assert.doesNotMatch(writer, authoring)

    const admin = { ...ops, can_manage_lifecycle: true }
    const directory = render([admin, unrelated], { entry: undefined })
    assert.doesNotMatch(directory, /Manage Knowledge|New knowledge entry|Search Knowledge/)
    assert.doesNotMatch(directory, authoring)
    const managed = render([{ ...admin, can_create_knowledge: false }, unrelated])
    assert.match(managed, /File in a Knowledge area/)
    assert.match(managed, /Use this entry as the area index/)
    assert.match(managed, /Change maintenance DRI/)
    assert.match(managed, /Review proposal from OPS-4/)
    assert.doesNotMatch(managed, /Manage Knowledge|Manage knowledge entry|New knowledge entry/)
    assert.doesNotMatch(managed, authoring)
    assert.doesNotMatch(render([admin], { preview: true }), /New knowledge entry|File in a Knowledge area|Change maintenance DRI|Review proposal from/)
  } finally {
    delete fixture.pages['/knowledge']
    delete fixture.resources[detailUrl]
    fixture.state = []
  }
})

test('the public Brain detail reuses record links, relationships, activity and version history without edits', () => {
  const entry = {
    id: 3, key: 'OPS-3', project: 'OPS', title: 'Shared guide', summary: 'Current procedure',
    maintenance_dri: { name: 'River' }, can_assign_maintenance_dri: true, can_add_activity: true,
    last_activity: { id: 21, label: 'Procedure updated', at: '2026-12-10T18:30:00Z' },
    staged_work: [{ entry: 'OPS-3', source: 'OPS-5', staged_event_id: 31 }],
  }
  const task = { ...entry, record_kind: 'knowledge' }
  const support = {
    related: [{ id: 'OPS-4', type: 'ticket', title: 'Published follow-up' }], sources: [],
  }
  const event = {
    ...entry.last_activity, task_id: entry.id, task_key: entry.key, task_title: entry.title,
    action: 'log', actor: 'River', note: 'Visible activity',
  }
  const detail = '/tasks/OPS-3?knowledge_support=true'
  const activity = '/tasks/OPS-3/activity'
  const version = '/tasks/OPS-3/history/21'
  const props = {
    session: { data: { actor: { kind: 'portal' } } }, publicRead: true, search: 'Shared',
    entry: entry.key, project: 'OPS', RecordTools: KnowledgeRecordTools, onFullViewChange() {},
  }
  fixture.pages['/knowledge'] = { data: { items: [entry] } }
  fixture.pages[activity] = { data: { items: [event] } }
  fixture.resources[detail] = { data: { task, knowledge_support: support, can_log_activity: true, can_edit_details: true } }
  fixture.resources[version] = { data: { event, title: entry.title, brief: 'Prior procedure' } }
  fixture.resources['/tasks/OPS-4'] = { data: {
    task: { key: 'OPS-4', title: 'Published follow-up', state: 'done' }, brief: 'Public ticket context',
  } }
  try {
    const current = renderToStaticMarkup(React.createElement(Knowledge, props))
    assert.match(current, /Global graph/)
    assert.match(current, /aria-label="Graph view"/)
    assert.match(current, /Maintenance DRI <strong>River<\/strong>/)
    assert.match(current, /Procedure updated/)
    assert.match(current, /history=all/)
    assert.match(current, /class="record-edit-toggle" aria-label="Open full screen" aria-haspopup="dialog"/)
    assert.match(current, /ticket=OPS-4[^>]*>[^<]*<span class="ticket-id">OPS-4<\/span> Published follow-up/)
    assert.match(current, /Visible activity/)
    assert.match(current, /Review proposal from OPS-5/)
    assert.doesNotMatch(current, /Apply proposal|Withdraw proposal|Edit knowledge entry|Change maintenance DRI|Record Checkpoint/)

    const history = renderToStaticMarkup(React.createElement(Knowledge, { ...props, history: '21' }))
    assert.match(history, /History for OPS-3/)
    assert.match(history, /Prior procedure/)
    assert.match(history, /Version timeline/)
    assert.match(history, /Back to current version/)
    const linked = renderToStaticMarkup(React.createElement(Knowledge, { ...props, entry: undefined, ticket: 'OPS-4' }))
    assert.match(linked, /Public ticket context/)
    assert.match(linked, /Open full ticket/)
  } finally {
    delete fixture.pages['/knowledge']
    delete fixture.pages[activity]
    delete fixture.resources[detail]
    delete fixture.resources[version]
    delete fixture.resources['/tasks/OPS-4']
  }
})

test('exact Knowledge proposal review shows both briefs and a retained conflict', () => {
  const path = '/knowledge/OPS-3/stages/31'
  const props = { change: { entry: 'OPS-3', source: 'OPS-4', staged_event_id: 31 } }
  function render(data) {
    fixture.state = [true]
    fixture.resources[path] = { data }
    return renderToStaticMarkup(React.createElement(KnowledgeStageReview, props))
  }
  try {
    const review = { current_brief: 'Current procedure', proposed_brief: 'Proposed procedure', entry_revision: 28 }
    const settled = render({ ...review, can_reconcile: true })
    assert.match(settled, /Current procedure/)
    assert.match(settled, /Proposed procedure/)
    assert.doesNotMatch(settled, />Apply proposal<\/button>/)
    const conflict = render({ ...review, conflict: 'The current brief changed after staging.' })
    assert.match(conflict, /The current brief changed after staging\./)
    assert.match(conflict, /Proposed procedure/)
    assert.doesNotMatch(conflict, />Apply proposal<\/button>/)
  } finally {
    delete fixture.resources[path]
    fixture.state = []
  }
})

test('Knowledge search, order, and project survive sign-in alongside existing history links', () => {
  const fragment = knowledgeListHref('Team practices')
  assert.equal(fragment, '#knowledge?q=Team+practices')
  const sorted = knowledgeListHref('Team practices', { order: 'updated', project: 'OPS' })
  assert.equal(sorted, '#knowledge?q=Team+practices&order=updated&project=OPS')
  const returns = [
    [fragment, '/knowledge?q=Team+practices'],
    [sorted, '/knowledge?q=Team+practices&order=updated&project=OPS'],
    ['#knowledge?scope=assigned', '/knowledge?scope=assigned'],
    ['#knowledge?entry=OPS-1&history=2', '/knowledge/OPS-1?history=2'],
  ]
  for (const [hash, target] of returns) assert.equal(signInReturn(hash), target)
})

function signInReturn(hash) {
  return new URL(signInHref(hash), 'https://example.test/tasks/').searchParams.get('return_to')
}

test('sign-in preserves supported scoped routes and their filters', () => {
  for (const [hash, target] of [
    ['#board?project=LAB', '/tasks?project=LAB'],
    ['#project=LAB&section=queue-heading&owner=Avery', '/tasks?project=LAB&owner=Avery#queue-heading'],
    ['#scope=all&section=queue-heading&owner=Avery&current_work=all&hide_requests=true',
      '/tasks?scope=all&owner=Avery&current_work=all&hide_requests=true#queue-heading'],
    ['#project=LAB&section=queue-heading&owner=Avery&unfinished=true',
      '/tasks?project=LAB&owner=Avery&unfinished=true#queue-heading'],
    ['#activity?detail=all&project=LAB', '/activity?detail=all&project=LAB'],
    ['#stats?period=week&scope=all', '/stats?period=week&scope=all'],
    ['#notifications-needs-me?project=LAB', '/notifications?project=LAB&view=needs-me'],
    ['#team-overview?scope=all', '/team-overview?scope=all'],
    ['#knowledge?project=LAB&scope=assigned&q=glass', '/knowledge?project=LAB&scope=assigned&q=glass'],
  ]) assert.equal(signInReturn(hash), target)
  assert.equal(signInHref('#unknown'), './auth/login')
})

test('Watching sign-in preserves the selected Reports scope', () => {
  for (const [hash, target] of [
    ['#reports?view=watching', '/reports?view=watching'],
    ['#reports?project=OPS&view=watching', '/reports?project=OPS&view=watching'],
    ['#reports-all?view=watching', '/reports?view=watching&scope=all'],
  ]) assert.equal(signInReturn(hash), target)
})

test('ticket detail offers independent Watch buttons and reads legacy watch status', () => {
  const watchPath = '/tasks/T-7/watch'
  const task = { id: 7, key: 'T-7', title: 'Check the report', state: 'ready' }
  const session = { data: { actor: { id: 'Sam', kind: 'human' } } }
  const render = (status, viewer = session) => {
    fixture.resources[watchPath] = status
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskDetail, { id: task.key, session: viewer }))
  }
  fixture.resources['/tasks/T-7'] = { data: { task, sources: [], workers: [], checklist: [] } }
  try {
    const pending = render({ data: { watching: true, watch_mode: 'summary_only' }, pending: true })
    assert.match(pending, /aria-label="Summary watch for T-7" aria-pressed="true" aria-disabled="true"/)
    assert.match(pending, /aria-label="Inbox delivery for T-7" aria-pressed="false" aria-disabled="true"/)
    for (const [data, summary, inbox] of [
      [{ watching: true }, true, true],
      [{ watching: false }, false, false],
      [{ watching: true, watch_mode: 'inbox_only' }, false, true],
    ]) {
      const markup = render({ data })
      assert.match(markup, new RegExp(`aria-label="Summary watch for T-7" aria-pressed="${summary}"`))
      assert.match(markup, new RegExp(`aria-label="Inbox delivery for T-7" aria-pressed="${inbox}"`))
    }
    assert.match(render({ lastError: Error('Offline') }), /Unable to load watch settings\. Offline.*Retry watch settings/)
    assert.doesNotMatch(render({ data: { watching: true } }, {}), /Summary watch for T-7/)
  } finally {
    delete fixture.resources[watchPath]
    delete fixture.resources['/tasks/T-7']
  }
})

test('Goal detail retains both Goal Watch controls during refresh', () => {
  const path = '/tasks/T-7/goal'
  const goal = {
    goal_id: 'G-1', ticket: 'T-7', project: 'T', title: 'Watch goal reviews', state: 'open', watch_mode: 'summary_only',
  }
  const render = (data, signedIn = true) => {
    fixture.resources[path] = { data: { goal: data }, pending: true }
    fixture.state = []
    return renderToStaticMarkup(React.createElement(Goals, { ticket: 'T-7', project: 'T', signedIn }))
  }
  try {
    const markup = render(goal)
    assert.match(markup, /aria-label="Summary watch for Goal T-7" aria-pressed="true" aria-disabled="true"/)
    assert.match(markup, /aria-label="Inbox delivery for Goal T-7" aria-pressed="false" aria-disabled="true"/)
    const off = render({ ...goal, watch_mode: 'off' })
    assert.match(off, /aria-label="Summary watch for Goal T-7" aria-pressed="false"/)
    assert.match(off, /aria-label="Inbox delivery for Goal T-7" aria-pressed="false"/)
    assert.doesNotMatch(render(goal, false), /Summary watch for Goal T-7/)
    assert.doesNotMatch(render({ ...goal, ticket: null }), /Summary watch for Goal T-7/)
  } finally {
    delete fixture.resources[path]
  }
})

test('Ticket and Goal details show opted-in feedback with scoped replies and saved receipts', () => {
  const taskPath = '/tasks/T-7'
  const goalPath = '/tasks/T-7/goal'
  const task = { id: 7, key: 'T-7', title: 'Review the result', state: 'done' }
  const goal = { goal_id: 'G-1', ticket: task.key, project: 'T', title: task.title, state: 'open' }
  const feedback = {
    enabled: true, question: 'What should change?', can_submit: true,
    responses: [{
      id: 41, author: 'Avery', at: '2026-12-12T02:00:00Z',
      question: 'What was missing?', answer: 'Another example would help.',
    }],
  }
  function ticketDetail(data, signedIn) {
    fixture.resources[taskPath] = { data: { task, sources: [], workers: [], checklist: [], feedback: data } }
    return React.createElement(TaskDetail, { id: task.key, session: {
      data: { actor: { id: 'Sam', kind: signedIn ? 'human' : 'portal' } },
    } })
  }
  function goalDetail(data, signedIn) {
    fixture.resources[goalPath] = { data: { goal: { ...goal, feedback: data } } }
    return React.createElement(Goals, { ticket: task.key, project: 'T', signedIn })
  }
  try {
    for (const detail of [ticketDetail, goalDetail]) {
      const signed = renderToStaticMarkup(detail(feedback, true))
      assert.match(signed, /What should change\?/)
      assert.match(signed, /Feedback is saved on this record for its owner/)
      assert.match(signed, /class="ownership-form ask-reply-form"/)
      assert.match(signed, /class="acknowledgment-action acknowledgment-reply" type="submit" disabled/)
      const options = ['Keep it', 'Change it']
      const choiceForm = renderToStaticMarkup(detail({ ...feedback, options }, true))
      assert.match(choiceForm, /Choose an option.*type="radio".*Keep it.*Change it.*Other \(write an answer\)/)
      assert.doesNotMatch(renderToStaticMarkup(detail({ ...feedback, options: [] }, true)), /decision-choice/)
      for (const form of [signed, choiceForm]) {
        assert.match(form, /<button class="acknowledgment-action acknowledgment-reply" type="submit" disabled="" aria-disabled="true"><svg[^>]*class="lucide lucide-reply"[^>]*aria-hidden="true".*?<\/svg><span>Send reply<\/span><\/button>/)
      }
      assert.match(signed, /Recorded feedback.*Avery.*What was missing\?.*Another example would help\./)
      const portal = renderToStaticMarkup(detail(feedback, false))
      assert.match(portal, /Another example would help\./)
      assert.doesNotMatch(portal, /Send reply/)
      const disabled = renderToStaticMarkup(detail({ ...feedback, enabled: false }, true))
      assert.match(disabled, /Another example would help\./)
      assert.doesNotMatch(disabled, /Send reply|What should change\?/)
      const ineligible = renderToStaticMarkup(detail({ ...feedback, can_submit: false }, true))
      assert.doesNotMatch(ineligible, /Send reply/)
      assert.doesNotMatch(renderToStaticMarkup(detail(null, true)), /<h2[^>]*>Feedback<\/h2>/)
    }
  } finally {
    delete fixture.resources[taskPath]
    delete fixture.resources[goalPath]
  }
})

test('Reports Watching distinguishes Ticket and Goal delivery in the same watched work list', () => {
  const tasks = [
    { id: 7, key: 'T-7', title: 'Quiet watch', state: 'ready', watch_mode: 'summary_only' },
    { id: 8, key: 'T-8', title: 'Legacy watch', state: 'ready' },
    { id: 10, key: 'T-10', title: 'Watched both', state: 'ready', goal_kind: 'dated',
      watch_mode: 'summary_only', goal_watch_mode: 'inbox_only' },
    { id: 11, key: 'T-11', title: 'Watched goal', state: 'ready', goal_kind: 'dated',
      watch_mode: 'off', goal_watch_mode: 'summary_only' },
    { id: 12, key: 'T-12', title: 'Watched backing ticket', state: 'ready', goal_kind: 'dated',
      watch_mode: 'inbox_only', goal_watch_mode: 'off' },
  ]
  const current = { id: 9, key: 'T-9', title: 'Current work', state: 'in_progress' }
  fixture.pages['/reports'] = { data: { items: [{
    owner: 'Avery', profile: { name: 'Avery', kind: 'agent' }, watching_person: true,
    watched_tickets: { items: tasks }, tasks: [current],
  }] } }
  fixture.state = []
  try {
    const markup = renderToStaticMarkup(React.createElement(Reports, {
      project: 'T', viewer: { id: 'Sam', kind: 'human' }, assigneeView: 'watching',
    }))
    for (const [reference, summary, inbox] of [
      ['T-7', true, false], ['T-8', true, true], ['Ticket T-10', true, false],
      ['Goal T-10', false, true], ['Goal T-11', true, false], ['Ticket T-12', false, true],
    ]) {
      assert.match(markup, new RegExp(`<button[^>]*aria-label="Summary watch for ${reference}"[^>]*aria-pressed="${summary}"`))
      assert.match(markup, new RegExp(`<button[^>]*aria-label="Inbox delivery for ${reference}"[^>]*aria-pressed="${inbox}"`))
    }
    assert.match(markup, /href="#task-T-10\?view=goal&amp;project=T"[^>]*>.*?Watched both/)
    assert.match(markup, /href="#task-T-11\?view=goal&amp;project=T"[^>]*>.*?Watched goal/)
    assert.match(markup, /href="#task-12"[^>]*>.*?Watched backing ticket/)
    assert.match(markup, /href="#task-7"[^>]*>.*?Quiet watch/)
    assert.doesNotMatch(markup, /aria-label="(?:Summary watch|Inbox delivery) for (?:T-9|Ticket T-11|Goal T-12)"/)
    assert.match(markup, /<button[^>]*aria-label="Unwatch Avery"[^>]*><svg(?=[^>]*aria-hidden="true")[^>]*class="[^"]*lucide-eye-off[^"]*"/)
    assert.match(markup, /class="report-watching-work".*class="report-owner-section report-owner-watched".*class="report-owner-section report-owner-current"/)
  } finally {
    delete fixture.pages['/reports']
  }
})

test('history anchors the previous version and offers a return to the same record', () => {
  const props = { record: 'T-12', currentHref: '#knowledge?entry=T-12', knowledge: true }
  const event = { id: 54, label: 'Details updated', at: '2026-11-23T19:25:00Z', actor: 'Sam' }
  fixture.pages['/tasks/T-12/activity'] = { data: { items: [event] } }
  fixture.resources['/tasks/T-12/history/54'] = { data: {
    title: 'An earlier decision', brief: 'Use the earlier rule.', state: 'done', note: 'Work only', event,
    previous: { id: 50, at: '2026-11-23T19:20:00Z' },
    next: { id: 58, at: '2026-11-23T19:30:00Z' },
  } }
  try {
    const timeline = renderToStaticMarkup(React.createElement(RecordHistory, { ...props, history: 'all' }))
    assert.match(timeline, /aria-label="Version timeline"/)
    assert.match(timeline, /href="#knowledge\?entry=T-12&amp;history=54"[^>]*>.*?<span>Details updated<\/span>/)
    const version = renderToStaticMarkup(React.createElement(RecordHistory, { ...props, history: '54' }))
    assert.match(version, /href="#knowledge\?entry=T-12"[^>]*>.*?<span>Back to current version<\/span>/)
    assert.match(version, /href="#knowledge\?entry=T-12&amp;history=50"[^>]*>.*?<span>Previous version<\/span><\/span><small><time dateTime="2026-11-23T19:20:00Z"/)
    assert.match(version, /href="#knowledge\?entry=T-12&amp;history=58"[^>]*>.*?<span>Next version<\/span><\/span><small><time dateTime="2026-11-23T19:30:00Z"/)
    assert.match(version, /href="#knowledge\?entry=T-12&amp;history=54" aria-current="location"/)
    assert.match(version, /<h2>An earlier decision<\/h2>/)
    assert.match(version, /Use the earlier rule/)
    assert.match(version, /href="#event-54-log"/)
    assert.doesNotMatch(version, /class="status|Work only|<form/)
  } finally {
    delete fixture.pages['/tasks/T-12/activity']
    delete fixture.resources['/tasks/T-12/history/54']
  }
})

test('ticket views keep one order, scope and return context', () => {
  const currentHref = ticketDetailHref('T-12', 'view=goal&history=55&from-search=glass&search-type=ticket&search-project=all&decision-scope=T&decision-request=54')
  assert.equal(currentHref, '#task-T-12?scope=all&from-search=glass&search-type=ticket&search-project=all&decision-scope=T&decision-request=54')
  const nav = (hasGoal, current) => renderToStaticMarkup(React.createElement(TicketDetailNavigation, { currentHref, hasGoal, current }))
  const linked = nav(true, 'history')
  assert.deepEqual([...linked.matchAll(/<span>(Ticket|Goal|Progression|History)<\/span>/g)].map(match => match[1]),
    ['Ticket', 'Goal', 'Progression', 'History'])
  assert.match(linked, /<span class="navigation-link" aria-current="page">.*?<span>History<\/span>/)
  assert.match(nav(true, 'goal'), /decision-request=54&amp;history=all"[^>]*>.*?<span>History<\/span>/)
  assert.doesNotMatch(nav(false, 'ticket'), />Goal</)
})

test('ticket history shows the latest snapshot and reads details for an older selected event', () => {
  const props = { record: 'T-12', currentHref: '#task-T-12?project=T' }
  const latest = { id: 54, label: 'Details updated', at: '2026-11-23T19:25:43Z', actor: 'Sam',
    actor_profile: { name: 'Sam', avatar_url: '/tasks/api/v1/avatars/sam/example' }, details: 'Latest event evidence.' }
  const older = { id: 50, label: 'Checkpoint', at: '2026-11-23T19:25:07Z', actor: 'Sam' }
  const noProfile = { id: 53, label: 'Changed', at: '2026-11-23T19:25:25Z', actor: 'Raft agent', actor_profile: null }
  fixture.pages['/tasks/T-12/activity'] = filters => {
    assert.deepEqual(filters, { view: 'brief-history' })
    return { data: { items: [latest, noProfile], next_cursor: 54 } }
  }
  fixture.resources['/tasks/T-12/history/54?view=brief-history'] = { data: { title: 'Latest title', brief: 'Latest brief.', event: latest } }
  fixture.resources['/tasks/T-12/history/50?view=brief-history'] = { data: { title: null, brief: null, event: older } }
  fixture.resources['/activity/50'] = { data: { ...older, details: 'Older event evidence.' } }
  fixture.resourceReads = []
  try {
    const render = history => renderToStaticMarkup(React.createElement(RecordHistory, { ...props, history }))
    const current = render('all')
    assert.match(current, /aria-label="Ticket snapshot".*Latest brief\..*Event details.*Latest event evidence\..*Version timeline/s)
    assert.match(current, /class="version-timeline-meta".*src="\/tasks\/api\/v1\/avatars\/sam\/example".*?>Sam<\/span>/s)
    assert.match(current, /<span class="assignee-avatar initials" aria-hidden="true">RA<\/span>.*?Raft agent<\/span>/s)
    assert.match(current, /dateTime="2026-11-23T19:25:43Z">[^<]+:43/)
    const past = render('50')
    assert.match(past, /Title unavailable.*description was not recorded.*Older event evidence\..*Selected version/s)
    assert.match(past, /dateTime="2026-11-23T19:25:07Z">[^<]+:07/)
    assert.match(past, /href="#event-50-log"/)
    assert.doesNotMatch(render('99'), /Older event evidence|Latest brief/)
    assert.ok(fixture.resourceReads.includes('/activity/50'))
    assert.ok(!fixture.resourceReads.includes('/activity/99'))
  } finally {
    delete fixture.pages['/tasks/T-12/activity']
    delete fixture.resources['/tasks/T-12/history/54?view=brief-history']
    delete fixture.resources['/tasks/T-12/history/50?view=brief-history']
    delete fixture.resources['/activity/50']
    delete fixture.resourceReads
  }
})

test('an assignee returns to the current Reports scope', () => {
  const props = { owner: 'Sample owner', project: 'DEMO' }
  const path = queryPath('/assignee', props)
  fixture.resources[path] = { data: { pending_reports: [], has_outcomes: false, task_counts: {
    ready: 0, in_progress: 0, waiting: 0, human_review: 0, parked: 0,
  } } }
  try {
    const combined = renderToStaticMarkup(React.createElement(AssigneePage, { ...props, reportsHref: '#reports-all' }))
    assert.match(combined, /href="#reports-all"[^>]*>.*?<span>Back to Reports<\/span>/)
    const direct = renderToStaticMarkup(React.createElement(AssigneePage, props))
    assert.match(direct, /href="#reports"[^>]*>.*?<span>Back to Reports<\/span>/)
  } finally {
    delete fixture.resources[path]
  }
})

test('agent report headings follow its section links and retain a directly linked empty section', () => {
  const data = {
    profile: { kind: 'agent', name: 'Avery' },
    pending_reports: [],
    task_counts: { ready: 3, in_progress: 1, waiting: 0, parked: 0, human_review: 0, done: 0, closed: 0 },
  }
  const options = { allProjects: false, canEditGoal: true }
  const section = 'waiting-title'
  const links = assigneeReportSections(data, { ...options, section }).map(({ id }) => id)
  assert.deepEqual(links, [
    'dri-standing-goal-title', 'dri-milestones-title', 'now-title', 'ready-title', 'waiting-title',
    'outcomes-title', 'assignee-pending-reviews',
  ])
  assert.ok(assigneeReportSections(data, options).every(({ id }) => id !== section))

  const markup = renderToStaticMarkup(React.createElement(AssigneePage, {
    ...options, section, owner: 'Avery', project: 'T', profileResource: { data },
  }))
  assert.deepEqual(Array.from(markup.matchAll(/<h2 id="([^"]+)" tabindex="-1">/g), ([, id]) => id), links)
})

test('agent Postboard offers only eligible projects in All projects and no selector in one project', () => {
  const data = {
    profile: { kind: 'agent', name: 'Avery' }, pending_reports: [], projects: ['T', 'LAB', 'OLD'],
    postboard_projects: ['LAB', 'T'], postboard_available: true,
  }
  const render = allProjects => renderToStaticMarkup(React.createElement(AssigneePage, {
    owner: 'Avery', project: 'T', allProjects, profileResource: { data },
    projects: data.projects.map(prefix => ({ prefix, title: prefix + ' team' })),
    reportSections: assigneeReportSections(data, { allProjects }).filter(item => item.id === 'postboard-title'),
  }))
  const combined = render(true)
  assert.match(combined, /Postboard project/)
  assert.match(combined, /LAB · LAB team/)
  assert.match(combined, /T · T team/)
  assert.doesNotMatch(combined, /OLD team/)
  assert.match(render(false), /id="postboard-title"/)
  assert.doesNotMatch(render(false), /Postboard project/)
  data.postboard_projects = []
  assert.doesNotMatch(render(true), /id="postboard-title"/)
})

test('agent detail links to Done and Closed independently for the same assignee and project scope', () => {
  const owner = 'Avery'
  const data = {
    profile: { kind: 'agent', name: owner }, pending_reports: [],
    task_counts: { ready: 0, in_progress: 0, waiting: 0, parked: 0, human_review: 0, done: 23, closed: 21 },
  }
  const reads = []
  fixture.pages['/tasks'] = filters => {
    reads.push(filters)
    return { data: { items: [], next_cursor: 'next' }, loadMore() {} }
  }
  try {
    for (const allProjects of [false, true]) {
      const scope = allProjects ? { scope: 'all' } : { project: 'LAB' }
      const sections = assigneeReportSections(data, { allProjects })
      assert.deepEqual(sections.filter(section => section.state).map(({ id, count }) => [id, count]),
        [['done-title', 23], ['closed-title', 21]])
      const markup = renderToStaticMarkup(React.createElement(AssigneePage, {
        owner, project: 'LAB', allProjects, profileResource: { data },
      }))
      assert.deepEqual(reads.splice(0), [
        { dri: owner, state: 'done', ...scope, order: 'completed' },
        { dri: owner, state: 'closed', ...scope, order: undefined },
      ])
      const base = allProjects ? 'scope=all' : 'project=LAB'
      const queue = '#board?' + base + '&amp;section=queue-heading&amp;owner=Avery&amp;state='
      assert.ok(markup.includes('href="' + queue + 'done&amp;order=completed">View all Done tasks</a>'))
      assert.ok(markup.includes('href="' + queue + 'closed">View all Closed tasks</a>'))
    }
  } finally {
    delete fixture.pages['/tasks']
  }
})

test('signed agent detail labels the compact Watch and Unwatch buttons', () => {
  const data = { profile: { name: 'Avery', kind: 'agent' }, pending_reports: [] }
  const render = (watching, viewer = { id: 'Sam', kind: 'human' }) => renderToStaticMarkup(
    React.createElement(AssigneePage, { owner: 'Avery', project: 'T', viewer,
      profileResource: { data: { ...data, watching } } }),
  )
  assert.match(render(false), /<h1>Avery.*<button[^>]*aria-label="Watch Avery"[^>]*><svg[^>]*class="[^"]*lucide-eye(?:[ "])/)
  assert.match(render(true), /<h1>Avery.*<button[^>]*aria-label="Unwatch Avery"[^>]*><svg[^>]*class="[^"]*lucide-eye-off/)
  assert.doesNotMatch(render(true, null), /watch-icon-button/)
})

test('human reports share the activity section and use the selected project scope', () => {
  const owner = 'raft:human:sample'
  const profileResource = { data: {
    profile: { id: owner, kind: 'human', name: 'Sam' },
    pending_reports: [],
    has_outcomes: false,
    task_counts: { ready: 0, in_progress: 0, waiting: 0, human_review: 0, parked: 0 },
  } }
  const scopes = []
  fixture.pages['/activity'] = filters => {
    scopes.push(filters)
    return { data: { items: filters.scope === 'all' ? [] : [{
      id: 42, task_key: 'T-7', action: 'log', at: '2026-11-23T19:25:43Z',
      headline: 'Checked the sample report.',
    }] } }
  }
  try {
    const options = { allProjects: false, canEditGoal: false }
    assert.ok(assigneeReportSections(profileResource.data, options)
      .some(({ id }) => id === 'assignee-activity-title'))

    const render = allProjects => renderToStaticMarkup(React.createElement(AssigneePage, {
      owner, project: 'T', allProjects, profileResource,
    }))
    const project = render(false)
    assert.match(project, /What was done/)
    assert.match(project, /href="#event-42-log".*Checked the sample report\./)
    assert.doesNotMatch(project, /Pending reviews|Wake diagnostics|Needs you/)
    assert.match(render(true), /No reported activity\./)
    assert.deepEqual(scopes, [
      { actor: owner, project: 'T', detail: 'reports' },
      { actor: owner, scope: 'all', detail: 'reports' },
    ])
  } finally {
    delete fixture.pages['/activity']
  }
})

test('agent detail uses one Goals section with the old anchors and separate linked tickets', () => {
  const standing = { ticket: 'T-2', summary: 'Keep the work visible' }
  const milestone = { ticket: 'T-4', summary: 'Ship the preview', deadline: '2026-12-15' }
  const data = {
    profile: { kind: 'agent', name: 'Avery' }, pending_reports: [],
    standing_goal: standing, milestones: [milestone],
    goal_rows: [
      { ...standing, key: standing.ticket, kind: 'standing', profile_mode: 'standing-goal',
        latest_review: { at: '2026-12-08T18:00:00Z', event_id: 28, note: 'Scheduled review result.' },
        assessment: { source: 'on_demand', at: '2026-12-09T18:00:00Z', event_id: 29, reason: 'Assessment details.' } },
      { ...milestone, key: milestone.ticket, kind: 'dated', profile_mode: 'milestone',
        linked_work: [{ ticket: 'T-5', title: 'Check the preview' }] },
    ],
  }
  const options = { allProjects: false, canEditGoal: true }
  const sections = assigneeReportSections(data, options).map(({ id }) => id)
  assert.ok(sections.includes('profile-goals-title'))
  assert.ok(!sections.some(id => id.startsWith('dri-')))
  const markup = renderToStaticMarkup(React.createElement(AssigneePage, {
    ...options, owner: 'Avery', project: 'T', profileResource: { data },
  }))
  assert.match(markup, /<h2 id="profile-goals-title" tabindex="-1">Goals<\/h2>/)
  assert.match(markup, /<h3 id="dri-standing-goal-title"[^>]*>.*?Keep the work visible<\/a><\/span><\/h3>/)
  assert.match(markup, /<h3 id="dri-milestones-title"[^>]*>.*?Ship the preview<\/a><\/span><\/h3>/)
  assert.match(markup, /aria-label="Linked tickets".*?href="#task-T-5".*?Check the preview/)
  assert.match(markup, /aria-label="Edit Ship the preview"/)
  assert.match(markup, /Add milestone/)
  assert.match(markup, /href="#event-28-log"[^>]*>Reviewed /)
  assert.match(markup, /href="#event-29-log"[^>]*>Assessed /)
  assert.doesNotMatch(markup, /Assessment details\./)
})

test('the scoped profile offers a new standing Goal alongside existing editable Goals', () => {
  const first = { ticket: 'T-2', summary: 'Keep handoffs clear' }
  const second = { ticket: 'T-7', summary: 'Improve the phone layouts', keep_exploring: true }
  const standing = [first, second]
  const data = {
    profile: { kind: 'agent', name: 'Avery' }, pending_reports: [], standing_goal: first, standing_goals: standing,
    goal_rows: standing.map(goal => ({ ...goal, key: goal.ticket, kind: 'standing', profile_mode: 'standing-goal' })),
  }
  fixture.state = []
  const markup = renderToStaticMarkup(React.createElement(AssigneePage, {
    canEditGoal: true, owner: 'Avery', project: 'T', profileResource: { data },
  }))
  assert.match(markup, /aria-label="Edit Keep handoffs clear"/)
  assert.match(markup, /aria-label="Edit Improve the phone layouts"/)
  assert.match(markup, /Add standing goal/)
})

test('Needs you shows shared capacity and deadline metadata without deriving totals from visible rows', () => {
  const items = [
    { id: 'decision:9', kind: 'decision', ticket: 'T-1', title: 'Approve window', requester: 'Avery',
      priority: 'high', effort: 'S', points: 1, overdue: true, needed_by: '2026-12-25', time_zone: 'America/Los_Angeles' },
    { id: 'request:4', kind: 'request', intent: 'ask', ticket: 'T-3', title: 'Review layout', requester: 'Sam',
      priority: 'normal', effort: 'M', points: 2, needed_by: '2026-12-29', time_zone: 'Asia/Tokyo' },
  ]
  for (const [used, label] of [[0, '6 free'], [5, '1 free'], [6, 'Full'], [7, '1 over']]) {
    const capacity = { used, limit: 6, labels: { high: 'Immediate' } }
    const page = { pending: true, data: { items, capacity } }
    const html = renderToStaticMarkup(React.createElement(ReportRequests, { page, project: 'T' }))
    assert.ok(html.includes(`aria-valuetext="${used} of 6 points used · ${label}"`))
    assert.ok(html.includes(`aria-valuenow="${Math.min(100, used * 100 / 6)}"`))
    assert.ok(html.includes(`>${used}/6`))
    assert.match(html, /Immediate.*Effort S · 1 point<.*Overdue .*Dec 25, 2026.*America\/Los_Angeles/)
    assert.match(html, /Review layout.*Normal.*Effort M · 2 points.*Needed by .*Dec 29, 2026.*Asia\/Tokyo/)
    assert.doesNotMatch(html, /Loading|Withdraw|Send anyway/)
  }
})

test('Ask lines show urgency independently of effort, configured weights and local dates', () => {
  const render = fields => {
    const items = [{ id: 'request:4', kind: 'request', intent: 'ask', ticket: 'T-3', title: 'Review layout',
      requester: 'Sam', effort: 'M', points: 4, needed_by: '2026-12-29', time_zone: 'Asia/Tokyo', ...fields }]
    const page = { data: { items, capacity: { weights: { S: 1, M: 4, L: 50 } } } }
    return renderToStaticMarkup(React.createElement(ReportRequests, { page, project: 'T' }))
  }
  const priorities = ['low', 'modest', 'normal', 'elevated', 'high', 'critical']
  for (const [index, priority] of priorities.entries()) {
    const small = index >= 4
    const html = render({ priority, effort: small ? 'S' : 'L', points: small ? 1 : 50 })
    assert.equal(html.match(/data-filled="true"/g).length, index + 1)
    assert.ok(html.includes('<span></span>'.repeat(5 - index) + '</span>'))
    assert.ok(html.includes('urgency ' + (index + 1) + ' of 6'))
  }
  const normal = render({ priority: 'normal' })
  assert.match(normal, /class="ask-size" data-effort="M" aria-hidden="true">M</)
  assert.match(normal, /class="visually-hidden">Normal · urgency 3 of 6 Effort M · 4 points/)
  assert.doesNotMatch(normal, /ask-urgency/)
  assert.match(normal, /dateTime="2026-12-29" title="Asia[/]Tokyo"><span aria-hidden="true">Dec 29<.*class="visually-hidden">Dec 29, 2026 Asia[/]Tokyo</)
  const old = render({ priority: 'modest', urgency_label: 'Planned', urgency_level: 1, urgency_scale: 4, effort: null })
  assert.match(old, /class="ask-urgency" aria-hidden="true">Planned<.*urgency 1 of 4/)
  assert.equal(old.match(/data-filled/g).length, 1)
  assert.equal(old.match(/<span><[/]span>/g).length, 3)
  assert.doesNotMatch(old, /ask-size/)
})

test('Next preserves the deadline within a priority and Reports sorts tied urgency by deadline', () => {
  const items = ['2031-01-03', '2031-01-02', null].map((needed_by, index) => ({
    kind: 'request', intent: 'ask', id: 'request:' + (index + 1), ticket: 'T-8', title: needed_by || 'Undated',
    tags: ['copy'], effective_priority: 'critical', asked_at: '2026-12-16T01:00:00Z', needed_by,
  }))
  try {
    fixture.state = [null, { sort: 'priority', tag: 'copy', limit: 10 }, true]
    const html = renderToStaticMarkup(React.createElement(ReportRequests, { page: { data: { items } }, project: 'T' }))
    assert.match(html, /inbox-needed-by=2031-01-02.*inbox-needed-by=2031-01-03.*Undated/)
  } finally {
    fixture.state = []
  }
  const row = { ...items[1], type: 'question', at: items[1].asked_at, id: 2, item: { task_key: 'T-8' } }
  for (const sort of ['', 'priority', 'oldest']) {
    const href = inboxItemHref(row, 'T', { questions: true, sort })
    const pass = readAskInboxPass(new URLSearchParams(href.split('?')[1]))
    const next = new URLSearchParams(actionableInboxPath('T', { after: row, pass }).split('?')[1])
    const expected = [row.at, row.kind, row.id]
    if (sort !== 'oldest') expected.push('critical', '2031-01-02')
    assert.deepEqual(JSON.parse(next.get('before')), expected)
  }
})

test('Inbox ticket links preserve all six effective priorities for Next', () => {
  for (const priority of ['low', 'modest', 'normal', 'elevated', 'high', 'critical', 'unknown']) {
    const row = { type: 'question', kind: 'request', id: 72, at: '2026-12-16T01:00:00Z',
      effective_priority: priority, item: { task_key: 'T-8' } }
    const href = inboxItemHref(row, 'T', { questions: true, sort: 'priority' })
    const pass = readAskInboxPass(new URLSearchParams(href.split('?')[1]))
    const next = new URLSearchParams(actionableInboxPath('T', { after: row, pass }).split('?')[1])
    const expected = [row.at, row.kind, row.id]
    if (priority !== 'unknown') expected.push(priority)
    assert.deepEqual(JSON.parse(next.get('before')), expected)
  }
})

test('Reports keeps due decisions, FYIs and asks in server order with a scoped Inbox link', () => {
  const page = { data: { items: [
    { id: 'decision:9', asked_at: selected.at, effective_priority: 'high', kind: 'decision', ticket: 'T-1', requester: 'Avery', title: 'Move the meeting', detail: 'Is Friday okay?' },
    { id: 'request:12', kind: 'request', intent: 'fyi', ticket: 'T-2', requester: 'Blake', detail: 'Sent the agenda.' },
    { id: 'request:11', kind: 'request', intent: 'ask', ticket: 'T-3', requester: 'Sam', detail: 'Confirm the venue?' },
    { id: 'review:4', kind: 'review', ticket: 'T-4', requester: 'Sam', title: 'Review the venue' },
  ] } }
  fixture.state = [null, {}, true]
  const html = renderToStaticMarkup(React.createElement(ReportRequests, { page, project: 'T' }))
  assert.match(html, /aria-expanded="true" aria-controls="report-requests-body"/)
  assert.doesNotMatch(html, /Is Friday okay/)
  assert.match(html, /data-request-kind="decision".*data-priority="high".*needs-you-age.*<time.*data-request-kind="ask"/)
  const loading = data => renderToStaticMarkup(React.createElement(ReportRequests, { page: { pending: true, data }, project: 'T' }))
  assert.doesNotMatch(loading(), /Needs you|View all in Inbox/)
  assert.match(loading(page.data), /Needs you · 4.*Move the meeting.*Review the venue/)
  const combined = renderToStaticMarkup(React.createElement(ReportRequests, {
    previewLimit: 10, page: { data: { items: [...page.data.items,
      { id: 'request:13', kind: 'request', intent: 'ask', ticket: 'COURSE-5', requester: 'Avery', detail: 'Check the outline?' },
    ] } },
  }))
  assert.match(combined, /Needs you · 5.*Review the venue.*attention-request=13&amp;decision-scope=all.*Check the outline/)
  assert.equal(combined.match(/<li\b/g).length, 5)
  assert.equal(html.split('Move the meeting').length, 2)
  assert.match(html, /Needs you · 4.*decision-scope=T&amp;decision-request=9.*Move the meeting.*Avery.*T-1.*Sent the agenda.*data-request-kind="fyi".*Blake.*T-2.*Confirm the venue/)
  assert.match(html, /#inbox\?project=T.*View all in Inbox/)
  assert.equal(html.match(/Needs you/g).length, 1)
})

test('Needs you shows every match regardless of the Reports preview size', () => {
  fixture.state = [null, {}, true]
  for (const count of [6, 12]) {
    const items = Array.from({ length: count }, (_, i) => ({
      id: 'request:' + i, kind: 'request', intent: 'ask', ticket: 'T-' + i, title: 'Ask ' + i, requester: 'Sam',
    }))
    for (const previewLimit of [1, 3, 10]) {
      const html = renderToStaticMarkup(React.createElement(ReportRequests, {
        page: { data: { items } }, project: 'T', previewLimit,
      }))
      assert.ok(html.includes('Needs you · ' + count))
      assert.equal(html.match(/data-request-kind="ask"/g).length, count)
    }
  }
})

test('Needs you reads only the selected project on the signed-in human’s own report', () => {
  const owner = 'raft:human:sample'
  const project = 'COURSE'
  const props = { owner, project, revision: 3 }
  const path = queryPath('/assignee', { owner, project })
  const attentionPath = '/notifications/needs-you'
  fixture.resources[path] = { data: { profile: { id: owner, name: 'Sam' }, pending_reports: [], has_outcomes: false } }
  const scopes = []
  fixture.pages[attentionPath] = filters => {
    scopes.push(filters)
    return { data: { items: [
      { id: 'decision:1', ticket: 'COURSE-1', title: 'Choose a date', kind: 'decision',
        detail: 'Choose on Friday.', effective_priority: 'high' },
      { id: 'request:2', ticket: 'COURSE-2', title: 'Check the outline', kind: 'request', intent: 'fyi',
        asked_at: '2025-11-21T17:15:00Z', requester: 'Avery',
        requester_profile: { name: 'Avery Lane', avatar_url: '/avatars/avery.png' } },
      { id: 'request:3', ticket: 'COURSE-2', title: 'Confirm the figures', kind: 'request', intent: 'ask' },
      { id: 'review:peer:5', ticket: 'COURSE-5', title: 'Review the evidence', kind: 'review' },
      { id: 'request:6', ticket: 'COURSE-1', title: 'Choose the source', kind: 'request', intent: 'ask', has_choices: true },
    ] } }
  }
  const render = viewer => renderToStaticMarkup(React.createElement(AssigneePage, { ...props, viewer }))

  try {
    const otherHuman = { id: 'raft:human:other', name: 'Sam', kind: 'human' }
    const ownAgent = { id: owner, name: 'Sam', kind: 'agent' }
    for (const viewer of [null, otherHuman, ownAgent]) {
      assert.doesNotMatch(render(viewer), /Needs you|Choose a date/)
    }
    assert.deepEqual(scopes, [])

    const ownReport = render({ id: owner, name: 'Sam', kind: 'human' })
    assert.match(ownReport, /Needs you/)
    const [decision, dated, ask, review, question] = ownReport.match(/<a href="#task-COURSE-[125][^"]*"[^>]*>.*?<\/a>/g)
    assert.match(decision, /decision-scope=COURSE&amp;decision-request=1".*Choose a date/)
    assert.match(decision, /class="needs-you-task".*Choose a date.*class="needs-you-action".*<\/svg><\/span>Decision<\/span>/)
    assert.match(decision, /Choose a date.*class="needs-you-action".*data-priority="high".*Priority <\/span>High/)
    assert.match(decision, /lucide-diamond/)
    assert.doesNotMatch(decision, /Asked|<time|Choose on Friday/)
    assert.match(dated, /attention-request=2&amp;decision-scope=COURSE"/)
    assert.match(dated, /Check the outline.*aria-hidden="true".*<\/svg><\/span>FYI<\/span>.*<time dateTime="2025-11-21T17:15:00Z" title="[^"]+"/)
    assert.doesNotMatch(dated, /<button|Asked/)
    assert.match(dated, /class="inline-profile".*src="\/avatars\/avery.png".*Avery Lane/)
    assert.doesNotMatch(dated, />from\s+<span/)
    assert.match(ask, /attention-request=3&amp;decision-scope=COURSE".*Confirm the figures/)
    assert.match(ask, /<\/svg><\/span>Ask<\/span>/)
    assert.match(review, /href="#task-COURSE-5".*Review the evidence/)
    assert.match(review, /<\/svg><\/span>Review<\/span>/)
    assert.match(question, /<\/svg><\/span>Question<\/span>/)
    assert.match(question, /lucide-circle-question-mark/)
    assert.deepEqual(scopes, [{ project }])
  } finally {
    delete fixture.resources[path]
    delete fixture.pages[attentionPath]
  }
})

test('Reports puts personal, team and other-project requests under one toggle', () => {
  const path = '/notifications/team-asks'
  const personal = { id: 'request:1', kind: 'request', ticket: 'T-1', title: 'Review the plan' }
  const render = (items, teamAsks, elsewhere = 0) => renderToStaticMarkup(React.createElement(
    ReportRequests, { page: { data: { items } }, project: 'T', teamAsks, elsewhere },
  ))
  try {
    fixture.pages[path] = { data: { actionable_count: 9, items: [
      { item: { id: 8, task_id: 2, task_key: 'T-2', task_title: 'Pick a date', sender: 'Sam' } },
    ] } }
    fixture.state = [null, {}, true]
    const mixed = render([personal], true, 3)
    assert.equal(mixed.match(/aria-expanded=/g).length, 1)
    assert.match(mixed, /id="report-requests-body".*Needs you · 1.*Review the plan.*Team asks · 9.*audience=team.*Pick a date.*3 requests in other projects.*href="#inbox\?project=T">View all in Inbox/)
    assert.doesNotMatch(render([personal], false), /Team asks|Pick a date/)
    assert.match(render([], true), /report-requests-body.*Team asks · 9/)
    fixture.pages[path] = { error: { status: 503, message: 'Offline' } }
    assert.match(render([], true), /report-requests-body.*Team asks.*Retry/)
    assert.doesNotMatch(render([], false), /report-requests-body|Retry/)
  } finally {
    delete fixture.pages[path]
  }
})

test('Reports previews Needs you before the signed other-project notice', () => {
  const viewer = { id: 'raft:human:sample', name: 'Sam', kind: 'human' }
  const request = { id: 'request:2', kind: 'request', intent: 'ask', ticket: 'T-2', detail: 'Check the outline', requester: 'Avery' }
  const notice = /You have (?:1 request in another project|2 requests in other projects)\./
  const section = /<section class="request-brief reports-needs-you"[^>]*>(.*?)<\/section>/
  const render = ({ items = [], count = 0, error, pending, nextCursor, ...props }) => {
    fixture.pages['/reports'] = { data: { items: [], other_project_request_count: count } }
    fixture.pages['/notifications/needs-you'] = (filters, options) => {
      assert.equal(options.loadAll, true)
      assert.deepEqual(filters, props.projects ? { scope: 'all' } : { project: 'T' })
      return { data: error || pending ? undefined : { items, next_cursor: nextCursor }, error, pending }
    }
    return renderToStaticMarkup(React.createElement(Reports, { revision: 1, project: 'T', viewer, ...props }))
  }

  try {
    const decision = { id: 'decision:14', kind: 'decision', ticket: 'T-5', detail: 'Which format?', requester: 'Sam' }
    const last = { ...request, id: 'request:3', detail: 'Confirm the totals' }
    const both = render({ items: [decision, request, last], count: 1, nextCursor: 'next' })
    assert.match(both, /decision-request=14.*Which format.*Check the outline.*Confirm the totals/)
    assert.match(both, /Needs you · 3.*Agent · All agents.*Confirm the totals.*another project.*href="#inbox\?project=T">View all in Inbox/)
    assert.equal(both.match(/View all in Inbox/g).length, 1)
    assert.doesNotMatch(both, /Load more items that need you/)
    assert.match(both, /attention-request=2&amp;decision-scope=T/)
    assert.match(both, /Check the outline.*You have 1 request in another project\./)
    const elsewhereOnly = render({ count: 2 })
    assert.match(elsewhereOnly, /You have 2 requests in other projects\./)
    assert.doesNotMatch(elsewhereOnly, /View all in Inbox/)
    assert.match(elsewhereOnly, /href="#reports-all"[^>]*>All projects/)
    assert.match(elsewhereOnly, /href="#inbox\?scope=all"[^>]*>Inbox/)
    assert.match(section.exec(elsewhereOnly)[1], notice)
    assert.match(elsewhereOnly, /aria-controls="report-requests-body"/)
    assert.doesNotMatch(section.exec(render({ items: [request] }))[1], notice)
    assert.doesNotMatch(render({}), section)
    assert.doesNotMatch(render({ count: 2, viewer: null }), notice)
    assert.doesNotMatch(render({ count: 2, projects: [{ prefix: 'T', title: 'Tasks' }] }), notice)
    fixture.pages[null] = { error: { status: 503, message: 'Stale request error' } }
    const watching = render({ count: 2, assigneeView: 'watching' })
    assert.match(watching, notice)
    assert.doesNotMatch(watching, /Retry|Stale request error/)
    assert.doesNotMatch(render({ count: 2, pending: true }), notice)
    assert.match(render({ count: 2, error: { status: 503, message: 'Offline' } }), /Retry.*You have 2/)
    assert.doesNotMatch(render({ error: { status: 404 } }), section)
  } finally {
    delete fixture.pages['/reports']
    delete fixture.pages['/notifications/needs-you']
    delete fixture.pages[null]
  }
})

test('task reminders display the saved instant in the browser time zone', () => {
  const at = '2030-04-01T19:30:00Z'
  const browser = createTimeZoneFormatters(Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC')
  const expected = `<time dateTime="${at}">${browser.formatDay(at)} ${browser.formatClock(at)}</time>`
  const task = { id: 1, title: 'Resume the export', state: 'parked', dri: 'Avery' }
  const render = context => renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, {
    value: createTimeZoneFormatters('Asia/Shanghai'),
  }, React.createElement(TaskRow, { task: { ...task, context } })))

  const context = { defer_at: '2030-04-01T12:30:00-07:00', defer_until: at }
  assert.ok(render(context).includes(`Deferred until ${expected}`))
  assert.ok(render({ defer_until: at, wait_kind: 'external' }).includes(`Recheck at ${expected}`))
  const review = render({ ...context, review_after: '2030-04-01' })
  assert.match(review, /Review on or after <time dateTime="2030-04-01">2030-04-01<\/time>/)
  assert.doesNotMatch(review, /Deferred until/)
})

test('task reminder edits retain the exact instant in the selected board time zone', () => {
  const context = { defer_until: '2030-04-01T19:30:00Z' }

  const exact = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, {
    value: createTimeZoneFormatters('Asia/Shanghai'),
  }, React.createElement(ReminderDate, { path: '/tasks/1/reminder', exactTime: true, savedUntil: context.defer_until })))
  assert.match(exact, /<option value="time" selected="">Exact time<\/option>/)
  assert.match(exact, /Defer until \(Asia\/Shanghai\)/)
  assert.match(exact, /value="2030-04-02T03:30"/)
  assert.match(exact, /Clear reminder/)

  const recurringGoal = renderToStaticMarkup(React.createElement(ReminderDate, {
    path: '/tasks/2/reminder', exactTime: true, recurring: true,
  }))
  assert.match(recurringGoal, /one-off review alongside the recurring schedule/)
  assert.match(recurringGoal, /datetime-local/)
  assert.doesNotMatch(recurringGoal, /Date only/)

  const dateOnly = renderToStaticMarkup(React.createElement(ReminderDate, {
    path: '/notifications/requests/1/reminder', saved: '2030-04-01',
  }))
  assert.match(dateOnly, /Date \(Pacific time\)/)
  assert.doesNotMatch(dateOnly, /Exact time|datetime-local/)
})

test('ticket detail shows saved return paths without agent parking controls', () => {
  const task = { id: 1, key: 'T-1', event_id: 1, title: 'Check the export', state: 'ready',
    summary_label: 'Next step', dri: 'Avery', note: 'Inspect the export.', links: [] }
  const session = { data: { actor: { id: 'Avery', kind: 'agent' } } }
  function detail(changes, goal, viewer = session, availability) {
    fixture.resources = { '/tasks/1': { data: {
      task: { ...task, ...changes }, checklist: [], workers: [], sources: [], goal, can_edit_parking: availability,
    } } }
    fixture.pages = {}
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session: viewer }))
  }

  const parked = { state: 'parked' }
  const context = { review_after: '2030-04-01' }
  const readiness = { source_id: 2, source_key: 'T-2', criteria: 'Check the updated export.' }
  for (const viewer of [session, {}]) {
    const ready = detail({}, null, viewer, true)
    assert.match(ready, /Inspect the export\./)
    assert.doesNotMatch(ready, /Park work|Dependency review|Park task/)
    const scheduled = detail({ ...parked, context: { ...context, readiness } }, null, viewer, true)
    assert.match(scheduled, /<dt>Review date<\/dt><dd><time dateTime="2030-04-01">2030-04-01<\/time>/)
    assert.match(scheduled, /<dt>Review after done<\/dt><dd><a href="#task-2">/)
    assert.match(scheduled, /An accepted squash or explicit deferral also prompts review. Work does not restart automatically/)
    assert.doesNotMatch(scheduled, /Add a return path|Keep current return path|Clear reminder/)
    const timed = detail({ ...parked, context: { defer_until: '2030-04-01T12:01:00Z' } }, null, viewer, true)
    assert.match(timed, /<dt>Defer until<\/dt>/)
    assert.doesNotMatch(timed, /Review after done|Dependency review|Edit parking|Park task/)
  }
})

test('Stats keeps the agent name in the row header beside a photo or initials', () => {
  const from = '2026-11-21T05:00:00Z'
  const to = '2026-11-21T06:00:00Z'
  const photo = 'https://tasks.example.test/tasks/api/v1/avatars/fixture/digest'
  fixture.resources = {
    '/stats?period=day&readings=summary': { data: {
      from, to, bucket_seconds: 3600, buckets: [{ from, to, dris: 1, workers: 0 }],
      activity: {
        events: 7, completions: 2, tasknote_events: 0, tasks: [], task_count: 0, agent_count: 2, other_events: 0,
        agents: [
          { name: 'Portrait Agent', avatar_url: photo, events: 4, completions: 2 },
          { name: 'Missing Photo', events: 3, completions: 0 },
        ],
      },
      worker_hours: { elapsed_seconds: 0, measured_runs: 0, unclosed_runs: 0, invalid_runs: 0 },
    } },
  }
  fixture.state = []
  const markup = renderToStaticMarkup(React.createElement(Stats))
  assert.match(markup, /<th scope="row"><span class="inline-profile stats-agent"><span class="inline-media inline-avatar"><img class="assignee-avatar agent-avatar" src="[^"]+" width="19" height="19" alt=""\/><\/span>Portrait Agent<\/span><\/th><td>4<\/td><td>2<\/td>/)
  assert.ok(markup.includes(photo))
  assert.match(markup, /<span class="inline-media inline-avatar"><span class="assignee-avatar agent-avatar initials" aria-hidden="true">MP<\/span><\/span>Missing Photo<\/span>/)

  fixture.state = ['agent', null, { path: '/stats?period=day&readings=summary', revision: 0 }, photo]
  const failed = renderToStaticMarkup(React.createElement(Stats))
  assert.match(failed, /<span class="inline-media inline-avatar"><span class="assignee-avatar agent-avatar initials" aria-hidden="true">PA<\/span><\/span>Portrait Agent<\/span>/)
  assert.ok(!failed.includes(photo))
})

const selected = {
  id: 18,
  task_id: 1,
  task_title: 'Check the CSV',
  actor: 'Morgan',
  at: '2026-11-21T05:00:00Z',
  action: 'log',
  label: 'Activity logged',
  note: 'The header was fixed.',
  headline: 'The header was fixed.',
  links: [],
}

test('Stats separates creation timing from in-window delay totals and covers missing history', () => {
  const from = '2026-11-20T05:00:00Z'
  const to = '2026-11-20T06:00:00Z'
  fixture.state = []
  const timing = { measured: 1, eligible: 2, unknown: 1, median_seconds: 900, examples: [] }
  const metrics = {
    creation_to_done: { ...timing, mean_seconds: 900 },
    waiting: { seconds: 180, agent: 120, human: 60, other: 0 },
    parked: { seconds: 300, human: 0, agent: 120, other: 180 }, unknown_intervals: 1,
  }
  const data = {
    from, to, period: 'hour', bucket_seconds: 300,
    buckets: [{ from, to, dris: 1, workers: 0, new: 1, done: 2, closed: 0 }],
    worker_hours: { elapsed_seconds: 0, measured_runs: 0, unclosed_runs: 0, invalid_runs: 0 },
    activity: { events: 1, completions: 2, tasks: [], task_count: 0, agents: [], agent_count: 0, other_events: 1 },
    ticket_flow: { new: 1, done: 2, closed: 0, start_to_done: timing, lifecycle: {
      ...metrics, by_dri: [{ id: 'agent-1', name: 'Avery', ...metrics }],
    } },
  }
  const zone = createTimeZoneFormatters('America/Los_Angeles')
  const render = () => renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: zone },
    React.createElement(Stats, { period: 'hour', statsResource: { data } })))
  const markup = render()
  assert.match(markup, /Mean creation to Done<\/dt><dd>15 min/)
  assert.match(markup, /Median creation to Done<\/dt><dd>15 min/)
  assert.match(markup, /Total<\/th><td>3 min<\/td><td>5 min/)
  assert.match(markup, /Human<\/th><td>1 min<\/td><td>0 s/)
  assert.match(markup, /Incomplete totals/)
  assert.match(markup, /Break down by current DRI.*<summary>Avery<\/summary>/)
  delete data.ticket_flow.lifecycle
  fixture.state = []
  assert.doesNotMatch(render(), /Ticket lifetime and delays/)
})

test('Stats uses current states and keeps window and agent completion totals', () => {
  const from = '2026-11-20T05:00:00Z'
  const to = '2026-11-21T05:00:00Z'
  fixture.state = []
  fixture.resources = {
    '/stats?period=day&readings=summary': { data: {
      from, to, bucket_seconds: 3600, buckets: [{ from, to, dris: 1, workers: 1 }],
      worker_hours: { elapsed_seconds: 0, measured_runs: 0, unclosed_runs: 0, invalid_runs: 0 },
      activity: {
        events: 9, completions: 2, tasknote_events: 1,
        tasks: [
          { id: 5, key: 'T-5', title: 'Active work', state: 'in_progress', events: 1,
            reported_progress: { id: 91, at: from } },
          { id: 1, key: 'T-1', title: 'Historical completion', state: 'done', events: 4, completions: 0, has_tasknote: 1, tasknote_events: 1 },
          { id: 2, key: 'DEMO-1', title: 'Document the caveats', state: 'human_review', events: 3, completions: 2 },
          { id: 3, title: 'Legacy snapshot', events: 1, completions: 0 },
          { id: 4, key: 'DEMO-2', title: 'An abandoned duplicate', state: 'done', display_state: 'closed',
            events: 1, completions: 0 },
        ],
        task_count: 5,
        agents: [{ name: 'Avery Agent', events: 5, completions: 2 }],
        agent_count: 1, other_events: 4,
      },
    } },
  }
  const zone = createTimeZoneFormatters('America/Los_Angeles')
  const markup = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: zone }, React.createElement(Stats)))
  assert.match(markup, /datetime="2026-11-20T05:00:00Z">Nov 19, 2026.*9:00\s*PM PST<\/time>/i)
  assert.match(markup, /<dt>Activity events<\/dt><dd>9<\/dd>/)
  assert.match(markup, /<dt>Recorded Done<\/dt><dd>2<\/dd>/)
  assert.match(markup, /<th scope="col">Status<\/th>/)
  assert.match(markup, /1 DRI, 1 worker"/)
  assert.match(markup, /4 events came from other actors or sources\./)
  assert.match(markup, /href="#task-1".*?Historical completion<\/a><\/th><td>4<\/td><td><span class="status done">Done<\/span>/)
  assert.match(markup, /href="#task-DEMO-1"><span class="ticket-id">DEMO-1<\/span> Document the caveats<\/a>/)
  assert.match(markup, /href="#task-3"><span class="ticket-id">T-3<\/span> Legacy snapshot<\/a>/)
  assert.match(markup, /class="status human_review">Assigned to human<\/span>/)
  assert.match(markup, /class="status closed">Closed<\/span>/)
  assert.match(markup, /<td>Unavailable<\/td>/)
  assert.match(markup, />Avery Agent<\/span><\/th><td>5<\/td><td>2<\/td>/)
  assert.match(markup, /Active work.*?class="status in_progress"/)
  assert.doesNotMatch(markup, /Last reported|event-91-log/)
  assert.doesNotMatch(markup, /TaskNote|Note events/i)
  assert.doesNotMatch(markup, />Refresh<\/button>/)
  assert.doesNotMatch(markup, />Retry<\/button>/)

  fixture.resources = { '/stats?period=day&readings=summary': { error: new Error('Temporary failure.') } }
  const failed = renderToStaticMarkup(React.createElement(Stats))
  assert.match(failed, /Unable to load stats. Temporary failure./)
  assert.match(failed, />Retry<\/button>/)
})

test('Stats displays one authorized delivery scope and distinguishes unsupported stages from missing pairs', () => {
  const from = '2026-11-20T05:00:00Z'
  const to = '2026-11-21T05:00:00Z'
  const empty = { samples: 0 }
  const zero = { samples: 1, p50_ms: 0, p95_ms: 0 }
  function group(carrier, kind, pickup = empty) {
    return { carrier, kind, cues: 1, acceptance: { accepted: 1 }, pickup: {},
      intervals: { eligible_to_acceptance: zero, acceptance_to_pickup: pickup, acceptance_to_delivery: empty } }
  }
  function render(fields) {
    fixture.state = []
    const data = {
      from, to, bucket_seconds: 3600, buckets: [{ from, to, dris: 1, workers: 1 }],
      worker_hours: { elapsed_seconds: 0 }, activity: { events: 1, completions: 0, tasks: [], agents: [] },
      ...fields,
    }
    return renderToStaticMarkup(React.createElement(Stats, { statsResource: { data } }))
  }
  const shared = { shared_delivery_latency: { groups: [group('external', 'ready')] } }
  const stalled = group('raft_app', 'in_progress')
  stalled.intervals.eligible_to_acceptance = empty
  const scoped = { delivery_latency: { groups: [stalled] } }
  const both = render({ ...shared, ...scoped })
  assert.equal(both.match(/Delivery and pickup latency/g)?.length, 1)
  assert.match(both, /role="radiogroup"[^>]*aria-label="Delivery metrics"/)
  assert.match(both, />Shared<.*>For your scope</)
  assert.match(both, /External carrier.*0 ms.*No paired timestamps/)
  assert.doesNotMatch(both, /Stalled work|Accepted to signed pickup/)
  const personal = render(scoped)
  assert.match(personal, /Stalled work.*Accepted to signed pickup.*No paired timestamps/)
  assert.doesNotMatch(personal, /Delivery metrics|Eligible to accepted|Accepted to observed delivery|Shared metrics/)
  assert.doesNotMatch(render(shared), /Delivery metrics|For your scope|Your scope/)
  assert.doesNotMatch(render({}), /Delivery and pickup latency|Delivery metrics/)
  assert.match(render({ delivery_latency: { groups: [] } }), /No delivery cues/)
  assert.match(render({ delivery_latency: { groups: [group('external', 'ready')] } }), /Accepted to signed pickup/)
  assert.match(render({ shared_delivery_latency: { groups: [group('external', 'ready', zero)] } }), /Accepted to signed pickup/)
})

test('Stats shows watcher coverage, leaves missing baseline values blank, and displays measured zero', () => {
  const from = '2026-11-21T05:00:00Z'
  const to = '2026-11-22T05:00:00Z'
  fixture.state = []
  fixture.resources = {
    '/stats?period=day&readings=summary': { data: {
      from, to, bucket_seconds: 3600, buckets: [{ from, to, dris: 0, workers: 0 }],
      activity: { events: 0, completions: 0, tasks: [], agents: [], task_count: 0, agent_count: 0, other_events: 0 },
      worker_hours: { elapsed_seconds: 0, measured_runs: 0, unclosed_runs: 0, invalid_runs: 0 },
      watcher_measurements: { cohorts: [
        { key: 'baseline', label: 'Bounded baseline', run_count: 5, metrics: {
          ready_at_first_idle: { mean: null, measured_runs: 0 },
          wake_to_start_seconds: { mean: 14.5, measured_runs: 2 },
        } },
        { key: 'repeat', label: 'Repeat watcher', run_count: 2, metrics: {
          ready_at_first_idle: { mean: 4, measured_runs: 2 },
          working_seconds: { mean: 73.449, measured_runs: 1 },
          completed_tasks: { mean: 0, measured_runs: 1 },
        } },
      ] },
    } },
  }
  const markup = renderToStaticMarkup(React.createElement(Stats))
  assert.match(markup, /Historical comparison/)
  assert.match(markup, /Publication date unavailable/)
  fixture.resources['/stats?period=day&readings=summary'].data.watcher_source = {
    event_id: 7269, published_at: '2026-11-22T10:10:06Z',
  }
  const dated = renderToStaticMarkup(React.createElement(Stats))
  assert.match(dated, /Published .*event-7269-log.*2026-11-22T10:10:06Z/)
  assert.match(dated, /Observation dates are incomplete/)
  assert.match(dated, /separate from totals for the selected period/)
  assert.match(markup, /<th scope="col">Bounded baseline<\/th><th scope="col">Repeat watcher<\/th>/)
  assert.match(markup, /<th scope="row">Observed runs<\/th><td>5<\/td><td>2<\/td>/)
  assert.match(markup, /<th scope="row">Runs with a Ready count<\/th><td>0<\/td><td>2<\/td>/)
  assert.match(markup, /<th scope="row">Ready at first idle sample<\/th><td><\/td><td>4/)
  assert.match(markup, /<th scope="row">Wake to recorded Start \(s\)<\/th><td>14\.5/)
  assert.match(markup, /<th scope="row">Sampled working time \(s\)<\/th><td><\/td><td>73\.4/)
  assert.match(markup, /<th scope="row">Tasks completed<\/th><td><\/td><td>0<div class="stats-note">1 measured<\/div>/)
})

test('both Stats sessions render Human attention from the scoped response', () => {
  fixture.state = []
  const from = '2026-11-21T05:00:00Z'
  const to = '2026-11-22T05:00:00Z'
  const data = {
    from, to, bucket_seconds: 3600, buckets: [{ from, to, dris: 0, workers: 0 }],
    activity: { events: 0, completions: 0, tasks: [], agents: [], task_count: 0, agent_count: 0, other_events: 0 },
    worker_hours: { elapsed_seconds: 0, measured_runs: 0, unclosed_runs: 0, invalid_runs: 0 },
  }
  const attention = {
    decisions_made: { count: 0, status: 'recorded' },
    questions_asked: { count: 4, status: 'recorded' },
    fyis_posted: { count: null, status: 'unavailable' },
  }
  const render = (signedIn, statsResource, period, project) => renderToStaticMarkup(
    React.createElement(Stats, { signedIn, statsResource, period, project }),
  )
  const expected = /<dt>Decisions made<\/dt><dd>0<\/dd>.*<dt>Questions asked<\/dt><dd>4<\/dd>.*<dt>FYIs posted<\/dt><dd>Unavailable<\/dd>/
  for (const project of [undefined, 'T']) {
    for (const period of ['hour', 'day', 'week']) {
      const markup = render(true, { data: { ...data, human_attention: attention } }, period, project)
      assert.equal(render(false, { data: { ...data, human_attention: attention } }, period, project), markup)
      assert.match(markup, expected)
      assert.ok(markup.indexOf('Time period') < markup.indexOf('Human attention'))
      assert.ok(markup.indexOf('Human attention') < markup.indexOf('Recorded activity and worker time'))
    }
  }
  const omitted = render(true, { data }, 'day', 'T')
  assert.equal(render(false, { data }, 'day', 'T'), omitted)
  assert.match(omitted, /<dt>Decisions made<\/dt><dd>Unavailable<\/dd>.*<dt>Questions asked<\/dt><dd>Unavailable<\/dd>.*<dt>FYIs posted<\/dt><dd>Unavailable<\/dd>/)
  const missingMetric = render(true, { data: { ...data, human_attention: { decisions_made: attention.decisions_made } } })
  assert.match(missingMetric, /<dt>Questions asked<\/dt><dd>Unavailable<\/dd>/)
  const loading = render(true, { pending: true })
  assert.doesNotMatch(loading, /Human attention/)
})

test('Agent working periods uses finer blocks alongside coarser Stats buckets in both scopes', () => {
  const at = (minute, seconds = 0) => new Date(Date.UTC(2026, 10, 21, 7, 58 + minute, seconds)).toISOString()
  const from = at(0)
  const to = at(25)
  const samples = [
    { state: 'unknown', raft_activity: 'online', raft_status: 'active; online', readings: [at(0, 17)] },
    { state: 'unknown', raft_activity: 'online', raft_status: 'active; online: Idle', readings: [at(1, 24)] },
    { state: 'idle', readings: [at(2)] },
    { state: 'unknown', readings: [at(3)] },
    { state: 'unknown', readings: [] },
    { state: 'unknown', raft_activity: 'error', raft_status: 'active; error', readings: [at(5)] },
    { state: 'unknown', raft_activity: 'thinking', raft_status: 'active; thinking', readings: [at(6)] },
    { state: 'unknown', raft_activity: 'error', raft_status: 'active; error', readings: [at(7)] },
  ]
  const intervals = [
    ...samples.map((sample, index) => ({ start_at: at(index), end_at: at(index + 1), ...sample })),
    { start_at: at(8), end_at: at(12), state: 'unknown', readings: [] },
    { start_at: at(12), end_at: at(13), state: 'unknown', raft_activity: 'offline', raft_status: 'stopped', readings: [at(12)] },
    { start_at: at(13), end_at: at(23), state: 'unknown', readings: [] },
    { start_at: at(23), end_at: at(24), state: 'idle', readings: [at(23)] },
    { start_at: at(24), end_at: to, state: 'unknown', readings: [] },
  ]
  const agents = [{ id: 'avery', name: 'Avery', intervals }]
  const snapshots = [
    [{ project: 'T' }, 'America/Los_Angeles'],
    [{ scope: 'all', projects: [{ project: 'T' }] }, 'UTC'],
  ]

  const cases = [
    { period: 'hour', seconds: 300, label: '1-minute', peakLabel: '5-minute', bars: [
      ['online', 0, 4], ['idle', 4, 8], ['error', 20, 4], ['active', 24, 4],
      ['error', 28, 4], ['offline', 48, 4], ['idle', 92, 4],
    ] },
    { period: 'day', seconds: 3600, label: '5-minute', peakLabel: '1-hour', bars: [
      ['online', 0, 8], ['active', 8, 20], ['error', 28, 20], ['offline', 48, 20], ['idle', 88, 12],
    ] },
    { period: 'week', seconds: 21600, label: '1-hour', peakLabel: '6-hour', bars: [['online', 0, 8], ['active', 8, 92]] },
  ]
  for (const [snapshot, timeZone] of snapshots) {
    for (const { period, seconds, label, peakLabel, bars } of cases) {
      fixture.state = []
      const data = {
        period, from, to, bucket_seconds: seconds, buckets: [{ from, to, dris: 0, workers: 0 }],
        activity: { events: 0, completions: 0, tasks: [], agents: [] },
        worker_hours: { elapsed_seconds: 0, measured_runs: 0, unclosed_runs: 0, invalid_runs: 0 },
        runtime_timeline: { from, to, agents, ...snapshot },
      }
      const markup = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, {
        value: createTimeZoneFormatters(timeZone),
      }, React.createElement(Stats, { project: snapshot.project, statsResource: { data } })))
      assert.match(markup, /class="runtime-state online" aria-hidden="true"><\/span><\/span>Online/)
      assert.match(markup, /class="runtime-state idle" aria-hidden="true"><\/span><\/span>Idle/)
      assert.match(markup, /class="runtime-key" aria-hidden="true"><\/span>No state evidence/)
      assert.ok(markup.includes(`The chart groups status into ${label} blocks`))
      assert.ok(markup.includes(`recorded intervals within a ${peakLabel} bucket.`))
      const axis = markup.match(/<div class="runtime-axis">(.*?)<\/div>/)[1]
      if (timeZone === 'UTC') assert.doesNotMatch(axis, /Nov/)
      else assert.match(axis, /Nov 20, 2026.*?Nov 21, 2026/)
      const track = markup.match(/<div class="runtime-track"[^>]*>(.*?)<\/div>/)[1]
      assert.deepEqual([...track.matchAll(/class="runtime-state (\w+)" style="left:([\d.]+)%;width:([\d.]+)%"/g)]
        .map(([, state, ...position]) => [state, ...position.map(value => Math.round(Number(value) * 1000) / 1000)]), bars)
      fixture.state = []
      const compact = { ...data, readings_on_demand: true, runtime_timeline: {
        ...data.runtime_timeline,
        agents: [{ ...agents[0], intervals: intervals.map(({ readings, ...row }) => ({ ...row, reading_count: readings.length })) }],
      } }
      const collapsed = renderToStaticMarkup(React.createElement(Stats, {
        project: snapshot.project, statsResource: { data: compact },
      }))
      assert.ok(collapsed.includes(track))
      assert.match(collapsed, /Intervals for Avery/)
      assert.doesNotMatch(collapsed, /Reading at|active; online/)
      assert.match(markup, /<li>Online · .*? · active; online<\/span><span> · Reading at <time dateTime="2026-11-21T07:58:17\.000Z"/)
      assert.match(markup, /<li>Idle · .*? · active; online: Idle<\/span><span> · Reading at <time dateTime="2026-11-21T07:59:24\.000Z"/)
      assert.match(markup, /<li>Unknown · .*?Reading at <time dateTime="2026-11-21T08:01:00\.000Z"/)
      assert.match(markup, /<li>No reading · <time dateTime="2026-11-21T08:02:00\.000Z"/)
      assert.match(markup, /<li>Offline · .*? · stopped<\/span><span> · Reading at/)
    }
  }
})

test('Runtime metrics keep measured zero, gaps, elapsed time and additive agent hours distinct', () => {
  const from = '2026-11-20T05:00:00Z'
  const to = '2026-11-20T06:00:00Z'
  const subagents = { peak: 2, average: 1.25, active_seconds: 3600, additive_seconds: 4500, measured: 2, unmeasured: 1 }
  const data = {
    project: 'T', period: 'hour', from, to, bucket_seconds: 300, buckets: [{ from, to, dris: 0, workers: 0 }],
    activity: { events: 0, completions: 0, tasks: [], agents: [] },
    worker_hours: { elapsed_seconds: 0, measured_runs: 0, unclosed_runs: 0, invalid_runs: 0 },
    runtime_metrics: {
      window_seconds: 3600, subagents,
      agents: { peak: 0, average: 0, active_seconds: 0, additive_seconds: 0, covered_seconds: 60, possible_seconds: 3600, longest_seconds: 0 },
      by_dri: [{ id: 'sample', name: 'Sample', active_seconds: null, longest_seconds: null, in_timeline: false, subagents }],
    },
  }
  const render = (project = 'T', period = 'hour') => {
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, {
      value: createTimeZoneFormatters('UTC'),
    }, React.createElement(Stats, { project, period, statsResource: { data } })))
  }
  const markup = render()
  assert.match(markup, /Average concurrent<\/th><td>0<\/td><td>1.25/)
  assert.match(markup, /Active time<\/th><td>0 s<\/td><td>1 hr/)
  assert.match(markup, /Agent hours<\/th><td>0 h<\/td><td>1.25 h/)
  assert.match(markup, /3,540 s missing/)
  assert.match(markup, /2 measured subagent runs · 1 untimed/)
  assert.match(markup, /No timeline.*Longest activity<\/dt><dd>Unavailable/)
  assert.doesNotMatch(render('LAB'), /Concurrency and active time/)
  assert.doesNotMatch(render('T', 'day'), /Concurrency and active time/)
  delete data.runtime_metrics
  assert.doesNotMatch(render(), /Concurrency and active time/)
})

test('Agent working periods shows directory readings distinctly alongside historical samples and gaps', () => {
  const at = (minute, seconds = 0) => new Date(Date.UTC(2026, 10, 21, 8, minute, seconds)).toISOString()
  const from = at(0)
  const to = at(10)
  const intervals = [
    { raft_activity: 'working', raft_status: 'active; working', readings: [at(0, 4)] },
    { directory_activity: 'busy', readings: [at(1, 12)] },
    { directory_activity: 'idle', readings: [at(2, 12)] },
    { raft_activity: 'online', raft_status: 'active; online: Idle', readings: [at(3, 4)] },
    { directory_activity: 'unknown', readings: [at(4, 12)] },
    { directory_activity: 'inactive', readings: [at(5, 12)] },
    { raft_activity: 'offline', raft_status: 'stopped', readings: [at(6, 4)] },
    { readings: [] },
    { readings: [at(8, 4)] },
    { state: 'idle', readings: [at(9, 4)] },
  ].map((sample, minute) => ({ state: 'unknown', start_at: at(minute), end_at: at(minute + 1), ...sample }))
  const agents = [{ id: 'avery', name: 'Avery', intervals }]
  for (const snapshot of [{ project: 'T' }, { scope: 'all', projects: [{ project: 'T' }] }]) {
    fixture.state = []
    const data = {
      period: 'hour', from, to, bucket_seconds: 300, buckets: [{ from, to, dris: 0, workers: 0 }],
      activity: { events: 0, completions: 0, tasks: [], agents: [] },
      worker_hours: { elapsed_seconds: 0, measured_runs: 0, unclosed_runs: 0, invalid_runs: 0 },
      runtime_timeline: { from, to, agents, ...snapshot },
    }
    const markup = renderToStaticMarkup(React.createElement(Stats, { project: snapshot.project, statsResource: { data } }))
    const legend = markup.match(/<ul class="runtime-legend"[^>]*>(.*?)<\/ul>/)[1]
    for (const label of ['Directory Busy', 'Directory Idle', 'Directory Unknown', 'Directory Inactive', 'Native Idle', 'Active', 'Offline', 'No state evidence']) {
      assert.ok(legend.includes(`>${label}</li>`))
    }
    const track = markup.match(/<div class="runtime-track"[^>]*>(.*?)<\/div>/)[1]
    assert.deepEqual([...track.matchAll(/class="runtime-state ([\w-]+)"/g)].map(([, state]) => state),
      ['active', 'busy', 'directory-idle', 'idle', 'unknown', 'inactive', 'offline', 'idle'])
    assert.match(markup, /<li>Active · .*? · active; working<\/span><span> · Reading at/)
    assert.match(markup, /Directory Busy combines Working and Thinking.*Directory Idle.*parent turn.*Online.*delivery.*child/)
    assert.match(markup, /<li>Native Idle · .*?active; online: Idle<\/span><span> · Reading at <time dateTime="2026-11-21T08:03:04\.000Z"/)
    assert.match(markup, /<li>Unknown · .*?Reading at <time dateTime="2026-11-21T08:08:04\.000Z"/)
    assert.match(markup, /<li>Idle · .*?Reading at <time dateTime="2026-11-21T08:09:04\.000Z"/)
    assert.match(markup, /<li>Directory Busy · .*?Reading at <time dateTime="2026-11-21T08:01:12\.000Z"/)
    assert.match(markup, /<li>Directory Idle · .*?Reading at <time dateTime="2026-11-21T08:02:12\.000Z"/)
    assert.match(markup, /<li>Directory Unknown · .*?Reading at <time dateTime="2026-11-21T08:04:12\.000Z"/)
    assert.match(markup, /<li>Directory Inactive · .*?Reading at <time dateTime="2026-11-21T08:05:12\.000Z"/)
    assert.match(markup, /<li>Offline · .*? · stopped<\/span><span> · Reading at/)
    assert.match(markup, /<li>No reading · <time dateTime="2026-11-21T08:07:00\.000Z"/)
  }
})

test('Activity and Outcomes agree on the local day and Outcomes has one continuation', () => {
  const event = { ...selected, action: 'done', label: 'Completed', task_key: 'COURSE-1', at: '2026-11-21T07:59:59Z' }
  for (const [zone, day, clock] of [
    ['America/Los_Angeles', '2026-11-20', /11:59\s*PM PST/],
    ['UTC', '2026-11-21', /7:59\s*AM UTC/],
  ]) {
    fixture.state = []
    fixture.resources = {}
    fixture.pages = {
      '/activity': { data: { items: [event] } },
      '/outcomes': filters => {
        assert.deepEqual(filters, { dri: 'Morgan', project: 'COURSE', time_zone: zone, order: 'newest' })
        return { data: { items: [event], next_cursor: event.id }, loadMore() {} }
      },
    }
    const markup = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, {
      value: createTimeZoneFormatters(zone),
    }, React.createElement(WorkLog), React.createElement(Outcomes, { owner: 'Morgan', project: 'COURSE' })))
    assert.equal((markup.match(new RegExp(`datetime="${day}"`, 'gi')) || []).length, 2)
    assert.match(markup, clock)
    assert.match(markup, /datetime="2026-11-21T07:59:59Z"/i)
    assert.match(markup, /href="#task-COURSE-1"/)
    assert.equal((markup.match(/aria-label="Load more outcomes"/g) || []).length, 1)
    assert.match(markup, /<\/ol><div class="list-continuation"><button[^>]+>Load more<\/button>/)
  }
})

function renderLog(items, linked, fragment = 'event-18-log', project) {
  fixture.pages = { '/activity': { data: { items } } }
  fixture.resources = { '/activity/18': linked }
  fixture.state = []
  return renderToStaticMarkup(React.createElement(WorkLog, { requested: 18, fragment, project }))
}

test('Activity shows routine events by default and treats the old detail option as redundant', () => {
  const creation = { ...selected, id: 19, action: 'create', label: 'Created', note: '', headline: '' }
  const started = { ...selected, id: 20, action: 'start', label: 'Started', note: '', headline: '' }
  for (const fragment of ['activity?project=T', 'activity?project=T&detail=all']) {
    fixture.state = []
    fixture.resources = {}
    fixture.pages = { '/activity': (filters, options) => {
      assert.deepEqual(filters, { project: 'T', actor: '', action: '', detail: 'all', omit_deleted: true, remaining_count: true })
      assert.deepEqual(options, { limit: 100, moreLimit: 20 })
      return { data: { items: [started, creation], next_cursor: 19 }, loadMore() {} }
    } }
    const markup = renderToStaticMarkup(React.createElement(WorkLog, { fragment, project: 'T' }))
    assert.match(markup, /id="event-20-log".*?>Started<\/span>.*?href="#event-20-log\?project=T"/s)
    assert.match(markup, /id="event-19-log".*?>Created<\/span>.*?href="#event-19-log\?project=T"/s)
    assert.match(markup, /data-active="false">Filters<\/button>/)
    assert.match(markup, /<option value="all" selected="">All events<\/option><option value="outcomes">Significant events<\/option>/)
    assert.match(markup, /aria-label="Load more activity"/)
    assert.doesNotMatch(markup, /Include routine activity|Clear filters/)
  }
})

test('the directly linked event stays visible when filters return no rows', () => {
  const markup = renderLog([], { data: selected }, 'event-18-log?actor=Taylor&action=done')
  assert.match(markup, /Linked event/)
  assert.match(markup, /id="event-18-log"/)
  assert.match(markup, /The header was fixed\./)
  assert.match(markup, /Clear filters/)
  assert.match(markup, /value="Taylor"/)
  assert.match(markup, /value="done" selected/)
  assert.doesNotMatch(markup, /No matching activity/)
})

test('Activity shows the linked event first and opens only its details', () => {
  const linked = { ...selected, details: 'The linked event has extra details.' }
  const other = { ...linked, id: 19, details: 'The other event has extra details.' }
  const markup = renderLog([other, linked], { data: { event: linked } }, 'event-18-log?project=T', 'T')
  const rows = [...markup.matchAll(/<li class="event-row activity-entry" id="event-(\d+)-log"[^>]*>(.*?)<\/li>/gs)]
  assert.deepEqual(rows.map(row => row[1]), ['18', '19'])
  assert.match(rows[0][2], /<details class="event-disclosure" open=""><summary>Details<\/summary>/)
  assert.match(rows[1][2], /<details class="event-disclosure"><summary>Details<\/summary>/)
  assert.match(rows[0][2], /href="#event-18-log\?project=T"/)
  assert.match(rows[1][2], /href="#event-19-log\?project=T"/)
})

test('Activity keeps audit labels in the same content column as the headline and metadata', () => {
  const reference = {
    ...selected, id: 19, note: 'Reference added.', headline: 'Reference added.',
    context: { audit: { action: 'reference-add', label: 'Request and design notes' } },
  }
  const markup = renderLog([reference], {}, 'activity?project=T', 'T')
  assert.match(markup, /class="activity-entry-content"><p[^>]*>Reference added\.<\/p><div class="activity-entry-line event-meta">.*?<\/div><p class="event-meta">Request and design notes<\/p>/s)
})

test('the Checkpoint filter preserves significance and restores the exact linked Activity request', () => {
  for (const detail of ['all', 'outcomes']) {
    const changes = []
    const fragment = `event-18-log?actor=Morgan&hide_requests=true&detail=${detail}`
    fixture.state = []
    fixture.pages = { '/activity': { data: { items: [selected] } } }
    fixture.resources = {}

    function ChangeFilter() {
      const tree = WorkLog({ requested: 18, fragment, onFiltersChange: (...args) => changes.push(args) })
      const filters = React.Children.toArray(tree.props.children).find(child => child.props.id === 'activity-filters')
      const action = filters.props.children[1].props.children[1]
      action.props.onChange({ target: { value: 'checkpoint' } })
      return tree
    }
    const initial = renderToStaticMarkup(React.createElement(ChangeFilter))
    assert.match(initial, /<option value="checkpoint">Checkpoint<\/option>/)
    const query = `actor=Morgan&action=checkpoint${detail === 'outcomes' ? '&detail=outcomes' : ''}&hide_requests=true`
    assert.deepEqual(changes, [[`event-18-log?${query}`, false]])
    assert.equal(signInReturn(`#${changes[0][0]}`), `/activity/events/18?${query}`)

    fixture.pages = {
      '/activity': filters => {
        assert.deepEqual(filters, {
          scope: 'all', actor: 'Morgan', action: 'checkpoint', detail, omit_deleted: true, hide_requests: true,
        })
        return { data: { items: [] } }
      },
    }
    const restored = renderToStaticMarkup(React.createElement(WorkLog, { requested: 18, fragment: changes[0][0] }))
    assert.match(restored, /value="checkpoint" selected/)
    assert.match(restored, new RegExp(`value="${detail}" selected`))
    assert.match(restored, /value="Morgan"/)
  }
})

test('task rows distinguish the current wait, decision and Ready states', t => {
  t.mock.method(Date, 'now', () => Date.parse('2026-11-21T08:00:00Z'))
  fixture.state = []
  const since = '2026-11-21T05:00:00Z'
  const task = { id: 1, title: 'Review the report', note: '', priority: 'high', at: since }
  const render = state => renderToStaticMarkup(React.createElement(TaskRow, { task: { ...task, ...state }, owner: false }))

  const blocked = render({ state: 'waiting', waiting_since: since, blockers: { tickets: [{ id: 2 }] } })
  assert.match(blocked, /dateTime="2026-11-21T05:00:00Z"/i)
  assert.match(blocked, />Blocked for 3 hours<\/time>/)
  assert.match(render({ state: 'waiting', waiting_since: since }), />Waiting for 3 hours<\/time>/)
  assert.match(render({ state: 'human_review', action: 'redirect-decision' }), />Unanswered for 3 hours<\/time>/)
  assert.doesNotMatch(render({ state: 'ready', waiting_since: since }), /(?:Waiting|Blocked|Unanswered) for 3 hours/)
  assert.doesNotMatch(render({ state: 'waiting', waiting_since: '2026-11-21' }), /<time/)
})

test('decision rows render block Markdown while ordinary queue notes stay compact', () => {
  const note = [
    'Compare **both exports**.',
    '',
    '- Keep the existing importer.',
    '- Check `schema.json`.',
    '',
    '```mermaid',
    'flowchart LR',
    'A --> B',
    '```',
  ].join('\n')
  const render = state => renderToStaticMarkup(React.createElement(TaskRow, {
    task: { id: 1, title: 'Review exports', note, state, at: '2026-11-21T05:00:00Z' },
    owner: false,
  }))
  const decision = render('human_review')
  assert.match(decision, /Compare <strong>both exports<\/strong>/)
  assert.match(decision, /<ul><li>Keep the existing importer\.<\/li><li>Check <code>schema\.json<\/code>\.<\/li><\/ul>/)
  assert.match(decision, /<pre><code>flowchart LR\nA --&gt; B\n<\/code><\/pre>/)
  assert.doesNotMatch(render('in_progress'), /<ul><li>Keep the existing importer/)
})

test('a deferred request keeps its original age and a handled request has no active age', t => {
  t.mock.method(Date, 'now', () => Date.parse('2026-11-21T08:00:00Z'))
  const request = { id: 4, task_id: 1, sender: 'Avery', reason: 'Review it.',
    intent: 'ask', raised_at: '2026-11-20T07:00:00Z', remind_on: '2026-11-22', links: [] }
  const zone = createTimeZoneFormatters('America/Los_Angeles')
  const render = (state, item) => {
    fixture.state = [state]
    fixture.pages = { '/notifications/requests': { data: { items: [item] } } }
    return renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: zone },
      React.createElement(AttentionRequests)))
  }

  const deferred = render('deferred', request)
  assert.match(deferred, /datetime="2026-11-20T07:00:00Z" title="Nov 19, 2026.*11:00\s*PM PST"/i)
  assert.match(deferred, />Unanswered for 1 day<\/time>/)
  assert.match(deferred, /2026-11-22/)
  assert.doesNotMatch(render('handled', { ...request, handled_at: '2026-11-21T06:00:00Z' }), /Unanswered/)
})

test('attention cards link a separate blocked ticket and report only a recorded Ready outcome', () => {
  const task = { id: 9, key: 'COURSE-3', title: 'Verify the release', ready_event_id: null }
  const item = { id: 8, task_id: 1, task_key: 'T-1', task_title: 'Ask for signoff', sender: 'Avery',
    reason: 'Review the build.', raised_at: '2026-11-21T07:00:00Z', links: [], unblocks: task }
  fixture.state = ['verbose']
  fixture.resources = {}
  fixture.pages = { '/notifications/inbox': { data: { items: [{
    key: 'request:8', id: 8, type: 'question', kind: 'request', state: 'open', at: item.raised_at, item,
  }] } } }
  const needsMe = renderToStaticMarkup(React.createElement(Notifications, { session: {}, verified: true, fragment: 'notifications-needs-me' }))
  assert.match(needsMe, /href="#task-1\?attention-request=8&amp;decision-scope=all&amp;inbox-at=2026-11-21T07%3A00%3A00Z&amp;inbox-type=question".*Ask for signoff/)
  assert.match(needsMe, /Unblocks <a href="#task-COURSE-3".*Verify the release/)
  assert.match(needsMe, /<span>Answer<\/span><\/a>/)
  assert.doesNotMatch(needsMe, /Mark handled|Mark read/)
  fixture.state = []
  const inbox = renderToStaticMarkup(React.createElement(Notifications, { session: {}, verified: true }))
  assert.match(inbox, /href="#task-1\?attention-request=8&amp;decision-scope=all&amp;inbox-at=2026-11-21T07%3A00%3A00Z".*Ask for signoff/)
  assert.match(inbox, /<span>Answer<\/span><\/a>/)
  assert.doesNotMatch(inbox, /Mark handled|Mark read/)

  const renderRequests = (state, request) => {
    fixture.state = [state]
    fixture.pages = { '/notifications/requests': { data: { items: [request] } } }
    return renderToStaticMarkup(React.createElement(AttentionRequests, state === 'open' ? { taskId: 1 } : {}))
  }
  assert.match(renderRequests('open', item), /Unblocks <a href="#task-COURSE-3".*Verify the release/)
  const informationalRequest = renderRequests('open', { ...item, intent: 'fyi', unblocks: null })
  assert.match(informationalRequest, /class="request-kind" data-request-kind="fyi"><span class="inline-media"><svg[^>]*aria-hidden="true"[^>]*>.*?<\/svg><\/span>FYI<\/span>/)
  assert.doesNotMatch(informationalRequest, /Unanswered/)
  assert.doesNotMatch(informationalRequest, /Unblocks|View Ready event/)
  const handled = { ...item, handled_at: '2026-11-21T08:00:00Z' }
  assert.doesNotMatch(renderRequests('handled', handled), /Moved|Unblocks|View Ready event/)
  const completed = renderRequests('handled', { ...handled, unblocks: { ...task, ready_event_id: 24 } })
  assert.match(completed, /Moved <a href="#task-COURSE-3".* to Ready/)
  assert.match(completed, /href="#event-24-log">View Ready event<\/a>/)
})

test('a plain ticket shows the recipient’s open acknowledgment in its own section', () => {
  const item = {
    id: 8, task_id: 1, task_key: 'T-1', sender: 'Avery', reason: 'Check the chart labels.',
    raised_at: '2026-11-21T07:00:00Z', links: [],
  }
  fixture.resources = { '/tasks/1': { data: {
    task: { id: 1, key: 'T-1', title: 'Review the chart', state: 'ready', summary_label: 'Next step', dri: 'Avery' },
    checklist: [], sources: [], workers: [],
  } } }
  fixture.pages = { '/notifications/requests': filters => {
    assert.deepEqual(filters, { state: 'open', task_id: 1, scope: 'all' })
    return { data: { items: [item] } }
  } }
  const render = kind => {
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskDetail, {
      id: 1, session: { data: { actor: { id: 'Sam', kind } } },
    }))
  }
  assert.match(render('human'), /aria-label="Acknowledgment"[^>]*>.*Check the chart labels.*Mark read/)
  assert.doesNotMatch(render('agent'), /Check the chart labels|Mark read/)
})

test('ticket attention hides stale requests while refreshing and preserves the handled receipt', () => {
  const item = { id: 8, task_id: 1, sender: 'Avery', reason: 'Check the rollout.',
    raised_at: '2026-11-21T07:00:00Z', links: [] }
  const render = (page, state = []) => {
    fixture.state = [...state]
    fixture.pages = { '/notifications/requests': filters => {
      assert.deepEqual(filters, { state: 'open', task_id: 1, scope: 'all' })
      return page
    } }
    return renderToStaticMarkup(React.createElement(AttentionRequests, { taskId: 1 }))
  }

  assert.equal(render({ data: { items: [] } }), '')
  const open = render({ data: { items: [item] } })
  assert.match(open, /aria-label="Acknowledgment".*Check the rollout\./)
  assert.match(open, /Mark read/)
  assert.doesNotMatch(open, /<summary>Attention requests/)

  const receipt = { id: 8, handled_at: '2026-11-21T08:00:00Z', unblocked_task_id: 2,
    unblocked_task_title: 'Verify the change', ready_event_id: 24 }
  const stale = render({ data: { items: [item] }, error: Error('Refresh failed.') })
  assert.match(stale, />Retry<\/button>/)
  assert.doesNotMatch(stale, /Mark read|Check the rollout\./)

  const cached = { items: [item], next_cursor: 2 }
  const invalidated = ['open', null, null, [], cached]
  const retrying = render({ data: cached, pending: true }, invalidated)
  assert.match(retrying, /acknowledgment-status.*Refreshing attention requests/)
  assert.doesNotMatch(retrying, /Mark read|Check the rollout\.|>Load more</)

  const background = render({ data: cached, pending: true })
  assert.match(background, /Mark read/)
  assert.doesNotMatch(background, /Refreshing attention requests|data-section-loading/)

  const paging = render({ data: cached, pending: true, loadingMore: true })
  assert.match(paging, /Mark read/)
  assert.match(paging, /Loading more attention requests/)

  const reloading = render({ data: cached, pending: true, loadingMore: true }, invalidated)
  assert.match(reloading, /acknowledgment-status.*Refreshing attention requests/)
  assert.doesNotMatch(reloading, /data-section-loading/)
  assert.doesNotMatch(reloading, /Mark read|Loading more/)
  const reloadFailure = render({ data: cached, moreError: Error('Refresh failed.') }, invalidated)
  assert.match(reloadFailure, /Unable to load attention requests\. Refresh failed\./)
  assert.doesNotMatch(reloadFailure, /Mark read|load more/)

  const after = render({ data: { items: [item] }, error: Error('Refresh failed.') },
    ['open', null, { receipt }, [item.id]])
  assert.match(after, /Unable to load attention requests\. Refresh failed\./)
  assert.match(after, />Retry<\/button>/)
  assert.match(after, /href="#event-24-log">View Ready event<\/a>/)
  assert.doesNotMatch(after, /Mark read|Check the rollout\./)
})

test('marking an FYI read keeps the remaining ticket acknowledgments visible during refresh', () => {
  const read = { id: 8, intent: 'fyi', sender: 'Avery', reason: 'The first update.',
    raised_at: '2026-11-26T16:00:00Z', links: [] }
  const sibling = { ...read, id: 7, reason: 'The remaining update.' }
  const receipt = { id: read.id, handled_at: '2026-11-26T17:00:00Z' }
  const render = (page, state, requestId) => {
    fixture.pages = { '/notifications/requests': page }
    fixture.state = [...state]
    return renderToStaticMarkup(React.createElement(AttentionRequests, { taskId: 1, requestId }))
  }

  const pending = render({ data: { items: [read, sibling] } }, ['open', read.id])
  assert.match(pending, /role="status".*Marking FYI read/)
  assert.match(pending, /The first update.*The remaining update/)

  const refreshing = render({ data: { items: [read, sibling] }, pending: true },
    ['open', null, { receipt, kind: 'fyi' }, [read.id]])
  assert.match(refreshing, /role="status".*Refreshing FYI messages/)
  assert.match(refreshing, /The first update.*aria-label="Mark read"[^>]*aria-disabled="true".*The remaining update.*Mark read/)
  assert.equal((refreshing.match(/aria-label="Defer"/g) || []).length, 2)
  assert.doesNotMatch(refreshing, /Message 8 marked read|Loading attention requests/)

  const exact = render({ data: { items: [read] }, pending: true },
    ['open', null, { receipt, kind: 'fyi' }, [read.id]], String(read.id))
  assert.match(exact, /Refreshing FYI messages.*The first update.*aria-label="Mark read"[^>]*aria-disabled="true"/)
  assert.doesNotMatch(exact, /Message 8 marked read|Loading attention requests|This request is unavailable/)

  const settled = render({ data: { items: [{ ...read, handled_at: receipt.handled_at }] } },
    ['open', null, { receipt, kind: 'fyi' }, [read.id]], String(read.id))
  assert.match(settled, /The first update.*aria-label="Read"[^>]*aria-disabled="true".*<\/footer><p[^>]*><span role="status">Message 8 marked read/)
  assert.doesNotMatch(settled, /aria-label="Defer"|Refreshing FYI messages/)

  const failure = render({ data: { items: [read, sibling] } },
    ['open', null, { id: read.id, kind: 'fyi', error: 'Try again.' }])
  assert.match(failure, /The first update.*Mark read.*The remaining update.*Mark read.*<\/ol><p role="alert"[^>]*>Try again/)
})

test('a linked ticket request shows the exact update and labeled acknowledgment actions', () => {
  const item = { id: 8, task_id: 1, sender: 'Avery', intent: 'fyi', reason: 'Daily review summary.',
    raised_at: '2026-11-26T16:00:00Z', links: [] }
  const render = request => {
    fixture.pages = { '/notifications/requests': filters => {
      assert.deepEqual(filters, { state: 'open', task_id: 1, request_id: '8', scope: 'all' })
      return { data: { items: [request] } }
    } }
    return renderToStaticMarkup(React.createElement(AttentionRequests, { taskId: 1, requestId: '8' }))
  }
  const markup = render(item)
  assert.match(markup, /Acknowledgment/)
  assert.match(markup, /Daily review summary/)
  assert.match(markup, /FYI<\/span><span class="relative-time"><button[^>]*aria-describedby="([^"]+)"[^>]*><time datetime="2026-11-26T16:00:00Z"/i)
  assert.match(markup, /Daily review summary.*<footer[^>]*>/)
  assert.match(markup, /<button[^>]*aria-label="Mark read"[^>]*><svg.*?<\/svg><span>Mark read<\/span><\/button>/)
  assert.match(markup, /<summary[^>]*aria-label="Defer"[^>]*><svg.*?<\/svg><span>Defer<\/span><\/summary>/)
  assert.doesNotMatch(markup, /Next inbox item|Skip to next Inbox item|Read and next/)
  assert.match(markup, /data-primary-action="current"/)
  assert.match(markup, /aria-live="polite"/)
  assert.match(render({ ...item, remind_on: '2026-12-01' }),
    /<summary[^>]*aria-label="Change deferral"[^>]*><svg.*?<\/svg><span>Change deferral<\/span><\/summary>/)
  const read = render({ ...item, handled_at: '2026-11-26T17:00:00Z' })
  assert.match(read,
    /<button[^>]*class="acknowledgment-action acknowledgment-read"[^>]*aria-label="Read"[^>]*aria-disabled="true"[^>]*><svg.*?<\/svg><span>Read<\/span><\/button>/)
  assert.doesNotMatch(read, /aria-label="Defer"|aria-label="Mark read"|data-primary-action=/)
})

test('refreshing an exact Ask receipt keeps loading inside the Ask section', () => {
  const item = { id: 8, intent: 'ask', sender: 'Avery', reason: 'Choose the export.',
    raised_at: '2026-11-26T16:00:00Z', links: [] }
  const data = { items: [item] }
  fixture.pages = { '/notifications/requests': { data, pending: true } }
  fixture.state = ['open']
  const retained = renderToStaticMarkup(React.createElement(AttentionRequests, { taskId: 1, requestId: '8' }))
  assert.match(retained, /aria-label="Ask".*Choose the export\./)
  assert.doesNotMatch(retained, /Refreshing attention requests|data-section-loading/)
  fixture.state = ['open', null, { kind: 'ask', personal: true,
    receipt: { id: 8, handled_at: '2026-11-26T17:00:00Z' } }, [8], data]
  const markup = renderToStaticMarkup(React.createElement(AttentionRequests, { taskId: 1, requestId: '8' }))
  assert.match(markup, /aria-label="Ask".*acknowledgment-status.*Refreshing attention requests/)
  assert.doesNotMatch(markup, /data-section-loading/)
  assert.doesNotMatch(markup, /aria-label="Acknowledgment"/)
})

test('Inbox highlights the current action only when no advance action is rendered', () => {
  const path = '/notifications/inbox?project=T&view=unified&limit=1&count=true'
  const next = { items: [{ kind: 'request', id: 9 }], actionable_count: 1 }
  const render = (resource, actionBar) => {
    fixture.resources[path] = resource
    fixture.state = []
    return renderToStaticMarkup(React.createElement(InboxReceiptActions, { project: 'T', actionBar }))
  }
  try {
    for (const label of ['Reply', 'Mark read']) {
      const advance = { label: label === 'Reply' ? 'Reply and next' : 'Read and next' }
      const actions = { primary: () => React.createElement('button', null, label), advance }
      assert.match(render({ data: next, pending: true }, actions), /data-primary-action="advance".*data-inbox-advance="true"/)
      for (const resource of [{ data: { items: [] } }, { pending: true }, { data: next, lastError: Error('Offline') }]) {
        const markup = render(resource, actions)
        assert.match(markup, /data-primary-action="current"/)
        assert.doesNotMatch(markup, /data-inbox-advance|Skip to next/)
      }
    }
    assert.doesNotMatch(render({ data: next }, {}), /data-primary-action/)
  } finally {
    delete fixture.resources[path]
  }
})

test('Inbox receipts keep the last successful state during a same-scope refresh', () => {
  const path = '/notifications/inbox?project=T&view=unified&limit=1&count=true'
  const next = { items: [{ kind: 'decision', id: 9 }], actionable_count: 2 }
  const render = (resource, feedback) => {
    fixture.resources[path] = resource
    fixture.state = [null, feedback]
    return renderToStaticMarkup(React.createElement(InboxReceiptActions, { project: 'T', revision: 3 }))
  }
  try {
    const pending = render({ pending: true })
    assert.doesNotMatch(pending, /Next inbox item|No open Inbox items remain/)
    assert.match(render({ data: next, pending: true }), />Next inbox item \(2 remaining\)<\/button>/)
    assert.match(render({ data: { ...next, actionable_count: 1 } }), />Next inbox item \(1 remaining\)<\/button>/)
    assert.match(render({ data: { items: [], actionable_count: 0 }, pending: true }), /No open Inbox items remain/)
    const failed = render({ data: next, lastError: Error('Temporary failure.'), pending: true })
    assert.doesNotMatch(failed, /Next inbox item/)
    assert.match(failed, /Could not refresh your Inbox.*<button[^>]*disabled="">Retry<\/button>/)
    const clicked = { path, data: next, message: 'Checking your Inbox again…' }
    assert.match(render({ lastError: Error('Retry failed.') }, clicked), />Retry<\/button>/)
    const fresh = { ...next }
    const recovered = render({ data: fresh }, clicked)
    assert.match(recovered, />Next inbox item \(2 remaining\)<\/button>/)
    assert.doesNotMatch(recovered, /Checking your Inbox again/)
    const laterRefresh = render({ data: fresh, pending: true }, clicked)
    assert.match(laterRefresh, />Next inbox item \(2 remaining\)<\/button>/)
    assert.doesNotMatch(laterRefresh, /Checking your Inbox again/)
  } finally {
    delete fixture.resources[path]
  }
})

test('an Ask receipt retains its filtered return and full count at the end of a pass', () => {
  const pass = { at: '2026-11-21T07:00:00Z', questions: true }
  const queue = { project: 'COURSE', view: 'unified', limit: 1, count: 'true', type: 'question' }
  const countPath = queryPath('/notifications/inbox', queue)
  const nextPath = queryPath('/notifications/inbox', {
    project: queue.project, view: queue.view, limit: queue.limit, count: queue.count,
    before: JSON.stringify([pass.at, 'request', 8]), type: queue.type,
  })
  fixture.state = []
  fixture.resources[countPath] = { data: { items: [], actionable_count: 2 } }
  fixture.resources[nextPath] = { data: { items: [], actionable_count: 0 } }
  try {
    const markup = renderToStaticMarkup(React.createElement(InboxReceiptActions, {
      project: 'COURSE', after: { kind: 'request', id: '8' }, pass, actionBar: {}, showAskCount: true,
    }))
    assert.match(markup, /aria-label="Next inbox item"[^>]*aria-disabled="true"/)
    assert.match(markup, /2 in inbox/)
    assert.match(markup, /No further Questions in this pass\./)
    assert.match(markup, /href="#inbox\?type=question&amp;project=COURSE"[^>]*><span class="navigation-label"><span[^>]*>Return to Inbox<\/span><span>Return to Inbox<\/span>/)
  } finally {
    delete fixture.resources[countPath]
    delete fixture.resources[nextPath]
  }
})

test('sent FYIs remain visible during a refresh without authoring controls', () => {
  const item = { id: 8, intent: 'fyi', recipient: 'Sam', reason: 'The old sample was checked.',
    raised_at: '2026-11-26T16:00:00Z', can_edit: true, revision: 0 }
  fixture.pages = { '/tasks/LAB-1/sent-requests': { data: { items: [item] }, pending: true } }
  try {
    const result = renderToStaticMarkup(React.createElement(SentAttentionRequests, {
      ticket: 'LAB-1',
    }))
    assert.match(result, /The old sample was checked/)
    assert.doesNotMatch(result, /Save FYI|Edit FYI|Cancel request/)
  } finally {
    fixture.pages = {}
  }
})

test('full and over-capacity sent receipts advise without restoring browser authoring', () => {
  try {
    for (const used of [5, 6, 7]) {
      const item = { id: 8, intent: 'ask', recipient: 'Sam', reason: 'Choose a date.',
        raised_at: '2026-11-26T16:00:00Z', capacity: { used, limit: 6 }, effort: 'M', points: 2 }
      fixture.pages = { '/tasks/LAB-1/sent-requests': { data: { items: [item] } } }
      const html = renderToStaticMarkup(React.createElement(SentAttentionRequests, { ticket: 'LAB-1' }))
      assert.equal(html.includes('You can still send.'), used >= 6)
      assert.match(html, /To Sam.*Effort M · 2 points.*Recipient capacity/)
      assert.doesNotMatch(html, /<form|<textarea|Send anyway/)
    }
  } finally {
    fixture.pages = {}
  }
})

test('sent requests keep open requests and saved answers readable', () => {
  const open = { id: 8, intent: 'ask', recipient: 'Sam', reason: 'Check the old sample.',
    raised_at: '2026-11-26T16:00:00Z' }
  const answered = { ...open, id: 9, reason: 'Review the new sample.', answer: 'The sample passed.',
    handled_at: '2026-11-26T17:00:00Z' }
  const decision = { ...answered, id: 8, intent: 'decision', answer: 'Ship the update.', answer_event_id: 101,
    acknowledged_at: '2026-11-26T17:12:00Z' }
  fixture.pages = { '/tasks/LAB-1/sent-requests': { data: { items: [open, answered, decision] } } }
  try {
    const result = renderToStaticMarkup(React.createElement(SentAttentionRequests, { ticket: 'LAB-1' }))
    assert.match(result, /Check the old sample/)
    assert.match(result, /Review the new sample/)
    assert.match(result, /The sample passed/)
    assert.match(result, /Ship the update/)
    assert.match(result, /href="#event-101-log"/)
    assert.match(result, /Acknowledged/)
    assert.equal(result.match(/View answer event/g)?.length, 1)
    assert.doesNotMatch(result, /Edit FYI|Cancel request/)
  } finally {
    fixture.pages = {}
  }
})

test('Inbox keeps dated and standing goals after actionable work and every loaded page', () => {
  fixture.resources = {
    '/notifications/preferences': { data: { task_creations: true } },
    '/notifications/work?scope=all&refresh_guidance=true': { data: {
      items: [
        { kind: 'ready', id: 1, key: 'T-1', title: 'Owned task' },
        { kind: 'review', id: 2, key: 'T-2', title: 'Independent check' },
        { kind: 'shared_ready', id: 3, key: 'T-3', title: 'Shared task' },
      ],
      dated_goals: [
        { project: 'T', summary: 'Review the cutover', deadline: '2020-11-28', ticket: 'T-42', health_status: 'pending_done' },
        { project: 'T', summary: 'Verify the import', deadline: '2030-12-03', ticket: 'T-43' },
      ],
      standing_goals: [{ project: 'COURSE', summary: 'Improve handoffs when the queue drains', ticket: 'COURSE-7' }],
    } },
  }
  const creation = (id, name) => ({ kind: 'creation', id, item: {
    id, task_id: id, task_key: `T-${id}`, task_title: name, at: '2026-11-21T07:00:00Z',
  } })
  const broadcast = creation(6, 'A task creation broadcast')
  const readiness = (id, name) => ({ kind: 'readiness', id, item: {
    id, key: `T-${id}`, title: name, source_id: 7, source_key: 'T-7', event_id: id,
  } })
  const first = readiness(4, 'A newer update')
  const second = readiness(5, 'An earlier update')
  function render(items, nextCursor) {
    fixture.state = []
    fixture.pages = { '/notifications/inbox': ({ view }) => view === 'updates' ? {
      data: { items: [broadcast, ...items], next_cursor: nextCursor }, loadMore: nextCursor ? () => {} : null,
    } : { data: { items: [] } } }
    const session = { data: { actor: { id: 'Avery', kind: 'agent' } } }
    return renderToStaticMarkup(React.createElement(Notifications, { session, verified: true }))
  }
  for (const [items, cursor] of [[[first], 'cursor'], [[first, second], null]]) {
    const markup = render(items, cursor)
    assert.doesNotMatch(markup, /Include new tasks|A task creation broadcast|>Project log<\//)
    assert.doesNotMatch(markup, /Task created activity/)
    const ordered = ['Owned task', 'Independent check', 'Shared task', ...items.map(row => row.item.title),
      ...(cursor ? ['Load more ready checks'] : []), 'Review the cutover', 'Verify the import', 'Improve handoffs when the queue drains']
    let previous = -1
    for (const title of ordered) {
      const position = markup.indexOf(title)
      assert.ok(position > previous, title)
      previous = position
    }
    assert.match(markup, /aria-label="Dated goals".*href="#task-T-42".*Review the cutover.*<time dateTime="2020-11-28">2020-11-28<\/time>.*Pending Done.*The Goal owner still needs to review the outcome\./)
    assert.doesNotMatch(markup, /Overdue/)
    assert.match(markup, /href="#task-T-43".*Verify the import.*<time dateTime="2030-12-03">2030-12-03<\/time>/)
    const standing = markup.slice(markup.indexOf('aria-label="Standing goals"'))
    assert.match(standing, /aria-label="Standing goals".*href="#task-COURSE-7">Standing goal<\/a>/)
    assert.doesNotMatch(standing, /<time/)
  }
})

test('Both Inbox views link only Feedback pickups and preserve the full previous Park reason', () => {
  const project = 'T'
  const actor = { id: 'Avery', name: 'Avery', kind: 'agent' }
  const work = { kind: 'ready', id: 1, key: 'T-1', title: 'Review the sample' }
  const reason = 'Waiting for design verification. ' + 'a'.repeat(64)
  const parked = { ...work, feedback_event: 27, feedback_previous_park_reason: reason }
  function notifications(item) {
    fixture.state = []
    fixture.pages = { '/notifications/inbox': { data: { items: [] } } }
    fixture.resources = { '/notifications/work?project=T&refresh_guidance=true': { data: { items: [item] } } }
    const session = { data: { actor } }
    return renderToStaticMarkup(React.createElement(Notifications, { session, verified: true, project }))
  }
  function management(item) {
    fixture.state = [0, actor.id]
    fixture.resources = { '/reports/agent-inbox?project=T': { data: { agents: [actor] } } }
    fixture.pages = { '/reports/agent-inbox': { data: {
      agent: actor, work: [item], wait_review: [], goal_occurrences: [], items: [], standing_goals: [], dated_goals: [],
    } } }
    return renderToStaticMarkup(React.createElement(AgentManagement, { project, canViewInbox: true }))
  }
  for (const render of [notifications, management]) {
    const link = /href="#event-27-log\?project=T"[^>]*>Feedback received<\/a>/
    const markup = render(parked)
    assert.match(markup, link)
    assert.ok(markup.includes('Previously Parked · ' + reason))
    const withoutReason = render({ ...work, feedback_event: 27 })
    assert.match(withoutReason, link)
    assert.doesNotMatch(withoutReason, /Previously Parked/)
    for (const item of [work, { ...work, feedback_previous_park_reason: reason }, { ...parked, kind: 'in_progress' }]) {
      const ordinary = render(item)
      assert.match(ordinary, item.kind === 'ready' ? /Ready to start/ : /Continue work in progress/)
      assert.doesNotMatch(ordinary, /Feedback received|Previously Parked|#event-27-log/)
    }
  }
})

test('Inbox handles dated goals as its only content and accepts older work responses', () => {
  fixture.state = []
  fixture.pages = { '/notifications/inbox': { data: { items: [] } } }
  const session = { data: { actor: { id: 'Avery', kind: 'agent' } } }
  function render(work) {
    fixture.resources = {
      '/notifications/preferences': { data: { task_creations: true } },
      '/notifications/open-count?scope=all': { data: { count: 0 } },
      '/notifications/work?scope=all&refresh_guidance=true': { data: { items: [], ...work } },
    }
    return renderToStaticMarkup(React.createElement(Notifications, { session, verified: true }))
  }

  const datedOnly = render({
    dated_goals: [{ project: 'COURSE', summary: 'Review the draft', deadline: '2030-11-28', ticket: 'COURSE-7' }],
    standing_goals: [],
  })
  assert.match(datedOnly, /href="#task-COURSE-7".*Review the draft/)
  assert.doesNotMatch(datedOnly, /aria-label="Next actionable work"/)

  const guided = render({
    standing_goals: [{ project: 'T', summary: 'Improve handoffs', ticket: 'T-5' }],
    goal_review_prompt: { project: 'T', source: 'project', prompt: 'Check the **sample**.' },
  })
  assert.match(guided, /Check the <strong>sample<\/strong>/)

  const older = render({ standing_goals: [{ project: 'T', summary: 'Improve handoffs' }] })
  assert.match(older, /#dri=Avery&amp;section=dri-standing-goal-title&amp;project=T.*Improve handoffs/)
  assert.doesNotMatch(older, /aria-label="Dated goals"/)
  assert.match(render({ standing_goals: [] }), /No open Inbox items/)
})

test('goal work uses an exact occurrence and retains its receipt in signed Inbox', async () => {
  const pause = { until: '2030-04-01T16:30:00Z', reason: 'Waiting for the sample.' }
  const explore = { kind: 'explore', key: 'explore:T-3:2030-04-01', ticket: 'T-3',
    watcher_pause: pause }
  const review = { kind: 'review', key: 'review:T-3:2030-04-01', ticket: 'T-3',
    due_at: '2030-04-01T16:00:00Z', goal_review_prompt: { prompt: 'Review the **sample**.' }, watcher_pause: pause }
  const items = [explore, review]
  const session = { data: { actor: { id: 'Avery', kind: 'agent' } } }
  fixture.state = []
  fixture.pages = { '/notifications/inbox': { data: { items: [] } } }
  fixture.resources = {
    '/notifications/open-count?scope=all': { data: { count: 0 } },
    '/notifications/work?scope=all&refresh_guidance=true': { data: { items: [], goal_occurrences: items } },
  }
  const zone = createTimeZoneFormatters('Asia/Tokyo')
  const inbox = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: zone },
    React.createElement(Notifications, { session, verified: true })))
  assert.match(inbox, /aria-label="Goal work".*<summary>Explore<\/summary>.*<summary>Scheduled Review<\/summary>/)
  assert.match(inbox, /Review the <strong>sample<\/strong>/)
  assert.match(inbox, /Evidence link \(optional\)/)
  const pauseLabel = `Automatic goal notices paused until <time dateTime="${pause.until}">${zone.formatTimestamp(pause.until)}</time> · ${pause.reason}`
  assert.equal(inbox.split(pauseLabel).length - 1, 2)
  assert.match(inbox, /No open Inbox items/)

  fixture.pages = {}
  fixture.resources['/tasks/3'] = { data: {
    task: { id: 3, key: 'T-3', title: 'Check the sample', state: 'parked', summary_label: 'Next step', dri: 'Avery' },
    goal: { kind: 'milestone', tickets: [] }, goal_occurrences: items, checklist: [], sources: [], workers: [],
  } }
  for (const actor of ['Avery', 'Blake']) {
    fixture.state = [true]
    const view = renderToStaticMarkup(React.createElement(TaskDetail, {
      id: 3, session: { data: { actor: { id: actor, kind: 'agent' } } },
    }))
    assert.doesNotMatch(view, /<summary>Explore<\/summary>|<summary>Scheduled Review<\/summary>/)
  }

  const sent = []
  let refreshed = 0
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    return { event_id: 32 }
  }
  try {
    fixture.state = []
    const panel = GoalOccurrences({ items, onChanged: () => refreshed++ })
    const list = React.Children.toArray(panel.props.children).find(child => child.type === 'ul')
    const first = React.Children.toArray(list.props.children)[0]
    const form = React.Children.toArray(first.props.children).at(-1)
    function renderOccurrence(element, state) {
      fixture.state = state
      fixture.directIds = ['fixture-review-confirmation']
      fixture.refs = [{ current: null }, { current: false }]
      fixture.captureEffect = () => {}
      try {
        const fields = element.type(element.props)
        return directForm(fields)
      } finally {
        delete fixture.directIds
        delete fixture.refs
        delete fixture.captureEffect
      }
    }
    renderOccurrence(form, ['  Verify the sample.  ', 'https://example.test/evidence'])
      .props.onSubmit({ preventDefault() {} })
    await Promise.resolve()
    assert.equal(refreshed, 1)
    assert.deepEqual(sent, [{ path: '/tasks/T-3/goal-occurrences/complete', method: 'POST', body: {
      occurrence_key: explore.key, note: 'Verify the sample.', url: 'https://example.test/evidence',
    } }])
    const reviewItem = React.Children.toArray(list.props.children)[1]
    const reviewForm = React.Children.toArray(reviewItem.props.children).at(-1)
    function submitReview(assessment) {
      renderOccurrence(reviewForm, ['  Review the sample.  ', '', assessment])
        .props.onSubmit({ preventDefault() {} })
    }
    const confirmationStates = []
    fixture.onSetState = value => confirmationStates.push(value)
    try {
      submitReview({ status: '', reason: '', next_action: '' })
      submitReview({ status: 'at_risk', reason: 'Delayed inputs', next_action: ' ' })
      assert.deepEqual(confirmationStates, [true, true])
      assert.equal(sent.length, 1)
    } finally {
      delete fixture.onSetState
    }
    submitReview({ status: 'at_risk', reason: '  Delayed inputs  ', next_action: '  Check the next import.  ' })
    await Promise.resolve()
    assert.deepEqual(sent[1], { path: '/tasks/T-3/goal-occurrences/complete', method: 'POST', body: {
      occurrence_key: review.key, note: 'Review the sample.',
      assessment: { status: 'at_risk', reason: 'Delayed inputs', next_action: 'Check the next import.' },
    } })
    const bypass = renderOccurrence(reviewForm, ['  Outcome alone.  ', 'https://example.test/evidence',
      { status: 'on_track', reason: 'Incomplete draft', next_action: '' }, true])
    const confirmation = React.Children.toArray(bypass.props.children)
      .find(child => child.props?.className === 'goal-review-confirmation')
    const warning = React.Children.toArray(confirmation.props.children)[0]
    assert.equal(warning.props.id, 'fixture-review-confirmation')
    const missing = React.Children.toArray(warning.props.children)[1]
    assert.deepEqual(React.Children.toArray(missing.props.children).map(item => item.props.children), ['Next action'])
    const confirm = React.Children.toArray(confirmation.props.children).at(-1).props.children[0]
    const confirmEvent = valid => ({ currentTarget: { form: { elements: { evidence_url: { reportValidity: () => valid } } } } })
    confirm.props.onClick(confirmEvent(false))
    assert.equal(sent.length, 2)
    confirm.props.onClick(confirmEvent(true))
    confirm.props.onClick(confirmEvent(true))
    await Promise.resolve()
    assert.deepEqual(sent[2], { path: '/tasks/T-3/goal-occurrences/complete', method: 'POST', body: {
      occurrence_key: review.key, note: 'Outcome alone.', url: 'https://example.test/evidence',
      force_without_assessment: true,
    } })
    assert.equal(sent.length, 3)
    fixture.state = [{ [explore.key]: { ...explore, eventId: 32 } }]
    const completed = renderToStaticMarkup(React.createElement(GoalOccurrences, { items: [review] }))
    assert.match(completed, /href="#event-32-log">Explore recorded<\/a>/)
    assert.match(completed, /<summary>Scheduled Review<\/summary>/)
    assert.match(inbox, /Goal status<select name="status">/)
    assert.match(inbox, /Record Scheduled Review<\/button><div hidden="" class="goal-review-confirmation"/)
    assert.match(inbox, /Missing assessment fields"><li>Goal status<\/li><li>Reason<\/li><li>Next action<\/li>/)
    assert.match(inbox, /Confirm completion without assessment<\/button>/)
  } finally {
    delete fixture.request
  }
})

test('Inbox retains the last signed empty state during refresh', () => {
  const empty = { data: { items: [] } }
  const failure = { error: Object.assign(Error('Try again later.'), { status: 503 }) }
  function render(updates, work, actor = { id: 'sam', kind: 'human' }) {
    fixture.state = []
    fixture.pages = { '/notifications/inbox': ({ view, state }) => view === 'unified' && state === 'active' ? updates : empty }
    fixture.resources = { '/notifications/work?scope=all&refresh_guidance=true': work }
    return renderToStaticMarkup(React.createElement(Notifications, { session: { data: { actor } }, verified: true }))
  }

  assert.match(render(empty), /No open Inbox items/)
  assert.match(render({ ...empty, pending: true }), /No open Inbox items/)
  assert.doesNotMatch(render({ pending: true }), /No open Inbox items/)
  const updateFailure = render({ ...empty, ...failure, retry() {} })
  assert.match(updateFailure, /Unable to load your inbox\. Try again later\./)
  assert.match(updateFailure, />Retry<\/button>/)
  assert.doesNotMatch(updateFailure, /No open Inbox items/)

  const agent = { id: 'Avery', kind: 'agent' }
  assert.match(render(empty, failure, agent), /Unable to load next actionable work\. Try again later\./)
  assert.doesNotMatch(render(empty, { error: Object.assign(Error('Not found.'), { status: 404 }) }, agent), /Unable to load/)
})

test('shared asks use signed project scopes without mounting the personal Inbox or its actions', () => {
  const sample = {
    id: 7, kind: 'question', ticket: 'T-8', ticket_title: 'Choose a format',
    question: 'Which format should we use? <button>Example</button>',
    sender: 'Avery', sender_profile: { name: 'Avery Lane' }, recipient: 'Blair', at: '2026-12-10T08:00:00Z', state: 'open',
  }
  const asks = (page, kind, project) => {
    const filters = []
    fixture.state = []
    fixture.pages = {
      '/notifications/inbox': () => assert.fail('The personal Inbox mounted in the shared view.'),
      '/notifications/asks': filter => { filters.push(filter); return page },
    }
    fixture.resources = {}
    const session = { data: { actor: kind && { id: kind + ':reader', kind }, sign_in_available: true } }
    const markup = renderToStaticMarkup(React.createElement(Notifications, {
      session, verified: Boolean(kind), project, fragment: 'notifications?view=all-asks',
    }))
    assert.deepEqual(filters, kind ? [project ? { project } : { scope: 'all' }] : [])
    return markup
  }

  const items = [sample, { ...sample, kind: 'decision', ticket: 'LAB-3', state: 'answered' }]
  const pages = asks({ data: { items, next_cursor: 'page-2' }, loadMore() {} }, 'human')
  assert.match(pages, /<h1 id="notifications">All asks<\/h1>/)
  assert.match(pages, /href="#inbox\?type=question&amp;scope=all">Your questions/)
  assert.match(pages, /href="#task-T-8"/)
  assert.match(pages, /href="#task-LAB-3"/)
  assert.match(pages, /Which format should we use\? &lt;button&gt;Example&lt;\/button&gt;/)
  assert.match(pages, /Avery Lane/)
  assert.match(pages, /To <span class="inline-profile".*Blair/)
  assert.match(pages, />Answered<\/span>/)
  assert.match(pages, /Load more asks/)
  assert.doesNotMatch(pages, /<form|attention-request|decision-request|Mark read|>Reply<|>Defer</)

  const scoped = asks({ data: { items: [sample] }, pending: true }, 'agent', 'T')
  assert.match(scoped, /href="#inbox\?type=question&amp;project=T">Your questions/)
  assert.match(scoped, /Choose a format/)
  assert.doesNotMatch(scoped, /LAB-3|Loading asks|Load more asks/)

  const empty = asks({ data: { items: [] } }, 'human', 'LAB')
  assert.match(empty, /No asks in this view/)
  assert.doesNotMatch(empty, /Choose a format|Load more asks/)

  assert.match(asks({}, null), /Sign in with Raft to view all asks/)
})

test('Needs you groups only matching flagged rows and keeps zero-capacity requests linked', () => {
  const items = ['critical', 'normal', 'elevated', 'low', 'modest', 'high'].map((priority, id) => ({
    id: 'request:' + (id + 1), kind: 'request', intent: 'ask', ticket: 'T-3', title: priority + ' sample',
    priority, effective_priority: priority, over_capacity: true, tags: id ? ['copy'] : [], requester: 'Sam',
  }))
  try {
    fixture.state = [null, { sort: 'priority', tag: 'copy', limit: 10 }, true]
    const page = { data: { items, capacity: { used: 12, limit: 0 } } }
    const html = renderToStaticMarkup(React.createElement(ReportRequests, { page, project: 'T' }))
    assert.match(html, /role="meter" aria-label="Ask capacity" aria-valuenow="100" aria-valuetext="12 of 0 points used · 12 over"/)
    assert.match(html, /aria-expanded="false".*Show more · 5 Asks over capacity<.*hidden="".*high sample.*elevated sample.*normal sample.*modest sample.*low sample/)
    assert.doesNotMatch(html, /critical sample/)
    assert.equal(html.match(/attention-request=/g).length, 5)
  } finally {
    fixture.state = []
  }
})

test('Inbox collapses flagged Asks behind their count while keeping links and actions', () => {
  const items = [1, 2, 3].map(id => ({ key: 'request:' + id, id, type: 'question', kind: 'request', state: 'open',
    item: { task_id: 8, task_key: 'T-8', task_title: 'Review copy', reason: 'Question ' + id, sender: 'Avery' },
    at: '2026-11-26T12:00:00Z', effort: 'S', over_capacity: id !== 2 }))
  const session = { data: { actor: { id: 'sam', kind: 'human' } } }
  fixture.pages = { '/notifications/inbox': filters => filters.state === 'active'
    ? { pending: true, data: { items } } : { data: { items: [] } } }
  try {
    const html = renderToStaticMarkup(React.createElement(Notifications, { session, verified: true, project: 'T' }))
    assert.match(html, /Question 2.*aria-expanded="false".*Show more · 2 Asks over capacity.*data-inbox-key="request:1" hidden="".*attention-request=1.*Answer.*Defer.*Question 3/)
    assert.equal(html.match(/data-inbox-key="request:\d" hidden/g).length, 2)
  } finally {
    fixture.pages = {}
  }
})

test('Inbox keeps the signed Ask totals, deadline, choices and Defer during a retained refresh', () => {
  const item = { id: 14, task_id: 8, task_key: 'T-8', task_title: 'Review copy', reason: 'When?',
    sender: 'Avery', choices: ['Today', 'Tomorrow'], links: [] }
  const row = { key: 'request:14', id: 14, type: 'question', kind: 'request', state: 'open', item,
    at: '2026-11-26T12:00:00Z', effort: 'M', points: 2, priority: 'low', needed_by: '2026-12-27' }
  const session = { data: { actor: { id: 'sam', kind: 'human' } } }
  fixture.pages = { '/notifications/inbox': filters => filters.state === 'active'
    ? { pending: true, data: { capacity: { used: 7, limit: 6 }, items: [row] } } : { data: { items: [] } } }
  try {
    for (const mode of ['compact', 'verbose']) {
      fixture.state = [mode]
      const html = renderToStaticMarkup(React.createElement(Notifications, { session, verified: true, project: 'T' }))
      assert.match(html, /7 of 6 points used · 1 over.*Low.*Effort M · 2 points.*Dec 27, 2026/)
      assert.match(html, /Answer.*Defer/)
      if (mode === 'verbose') assert.match(html, /Today · Tomorrow · Other/)
      else {
        assert.match(html, /unified-inbox-title.*Review copy.*request-lines-detail.*When[?]/)
        assert.doesNotMatch(html, /compact-work-excerpt/)
      }
    }
  } finally {
    fixture.pages = {}
    fixture.state = []
  }
})

test('Inbox shows scoped actions from the unified list and expands the same items in Verbose', () => {
  const session = { data: { actor: { id: 'sam', kind: 'human' } } }
  const at = '2026-11-26T12:00:00Z'
  const decision = { id: 7, key: 'T-7', event_id: 41, decision_request_id: 41, state: 'human_review', waiting_on: 'sam',
    title: 'Choose a format', note: 'Which format should we use?', context: { choices: ['CSV'] }, links: [] }
  const request = { id: 3, task_id: 8, task_key: 'T-8', task_title: 'Goal review', reason: 'The revised export passed.',
    sender: 'Avery', sender_profile: { name: 'Avery Lane', avatar_url: '/avatars/avery.png' }, raised_at: at, links: [] }
  const ask = { ...request, id: 4, reason: 'Please confirm the timing.', sender: 'Blair Hill', sender_profile: null }
  const event = { id: 56, task_id: 8, task_key: 'T-8', task_title: 'Goal review', actor: 'Avery',
    label: 'Activity logged', note: 'A watched task changed.', at, action: 'log' }
  let section = 'open'
  fixture.resources = {}
  fixture.pages = {
    '/notifications/inbox': filters => {
      if (filters.state === 'history') {
        assert.deepEqual(filters, { agent_options: 'true', project: 'T', view: 'unified', type: undefined, state: 'history' })
        return { data: { items: [] } }
      }
      assert.deepEqual(filters, { agent_options: 'true', project: 'T', view: 'unified', type: undefined, state: 'active', track_deadline: 'true' })
      return { data: { items: [
        { key: 'decision:41', id: 41, type: 'question', kind: 'decision', state: 'open', at, item: decision, effective_priority: 'high' },
        { key: 'request:3', id: 3, type: 'fyi', kind: 'request', state: section, at, item: request },
        { key: 'request:4', id: 4, type: 'question', kind: 'request', state: 'open', at, item: ask, effective_priority: 'low' },
        { key: 'watched:56', id: 56, type: 'watched', kind: 'watched', state: 'open', at, item: event },
      ] } }
    },
  }
  const render = (mode, drafts = {}) => {
    fixture.state = [mode, null, [], drafts]
    return renderToStaticMarkup(React.createElement(Notifications, { session, verified: true, project: 'T' }))
  }
  const compact = render('compact')
  assert.match(compact, /decision-scope=T&amp;decision-request=41.*Choose a format/)
  assert.match(compact, /attention-request=3.*The revised export passed/)
  assert.match(compact, /inbox-event=56&amp;project=T/)
  assert.match(compact, /<a[^>]*class="acknowledgment-action"[^>]*><svg[^>]*class="lucide lucide-reply"[^>]*aria-hidden="true"[^>]*>.*?<\/svg><span>Answer<\/span><\/a>/)
  assert.equal((compact.match(/<span>Answer<\/span><\/a>/g) || []).length, 2)
  assert.equal((compact.match(/aria-label="Mark read"/g) || []).length, 2)
  assert.equal((compact.match(/class="acknowledgment-action" type="button" aria-label="Mark read"/g) || []).length, 2)
  assert.match(compact, /unified-inbox-title.*Choose a format.*request-lines-detail.*Which format should we use\?.*unified-inbox-meta.*data-priority="high"/)
  const summary = compact.match(/data-inbox-key="request:3".*?<\/li>/)[0]
  assert.match(summary, /unified-inbox-title.*Goal review.*request-lines-detail.*The revised export passed\..*unified-inbox-meta.*Mark read.*Defer/)
  assert.doesNotMatch(summary, /compact-work-excerpt|ask-metadata|Answer/)
  assert.match(compact, /data-priority="low"/)
  assert.doesNotMatch(compact, /No open Inbox items|Next inbox item|data-priority="normal"/)
  const verbose = render('verbose')
  assert.match(verbose, /The revised export passed\./)
  assert.match(verbose, /Answer options · CSV · Other/)
  assert.deepEqual(verbose.match(/data-inbox-key="[^"]+"/g), compact.match(/data-inbox-key="[^"]+"/g))
  for (const markup of [compact, verbose]) {
    const fyiRow = markup.match(/data-inbox-key="request:3"[\s\S]*?<\/li>/)[0]
    const askRow = markup.match(/data-inbox-key="request:4"[\s\S]*?<\/li>/)[0]
    assert.match(fyiRow, /class="request-kind"[\s\S]*?lucide-info[\s\S]*?<\/svg><\/span>(?:<span class="visually-hidden">)?FYI/)
    assert.match(fyiRow, /class="inline-profile unified-inbox-sender"[\s\S]*?src="\/avatars\/avery.png"[\s\S]*?Avery Lane/)
    assert.match(askRow, /class="request-kind"[\s\S]*?lucide-message-circle[\s\S]*?<\/svg><\/span>Ask/)
    assert.match(askRow, /class="inline-profile unified-inbox-sender"[\s\S]*?class="assignee-avatar initials"[^>]*>BH<\/span>[\s\S]*?Blair Hill/)
    assert.doesNotMatch(fyiRow + askRow, />from\s+<span/)
  }
  Object.assign(request, { intent: 'fyi', revision: 0, fyi_target: 'displayed', ticket_event: 12 })
  for (const mode of ['compact', 'verbose']) {
    const current = render(mode)
    assert.equal((current.match(/Suggestion for the ticket owner/g) || []).length, 1)
    assert.match(current, /<textarea[^>]*rows="2".*aria-label="Read".*Defer/)
    assert.equal((current.match(/aria-label="Mark read"/g) || []).length, 1)
  }
  const drafts = { [JSON.stringify(['sam', 8, 3])]: { text: 'Private draft', target: 'displayed:0:12' } }
  for (section of ['open', 'deferred']) {
    const dirty = render('compact', drafts)
    assert.match(dirty, /data-reload-blocked="true".*Private draft.*aria-label="Suggest"/)
    assert.doesNotMatch(dirty, /Use updated version/)
  }
  request.revision++
  assert.match(render('compact', drafts), /Private draft.*Use updated version/)
  session.data.actor.id = 'other'
  assert.doesNotMatch(render('compact', drafts), /Private draft|data-reload-blocked="true"/)
  session.data.actor.id = 'sam'
  section = 'open'
  ask.choices = ['Today']
  assert.match(render('verbose'), /unified-inbox-message.*Answer options · Today · Other.*unified-inbox-actions.*unified-inbox-reply-toggle.*<span>Answer<\/span>/)
})

test('Inbox Goal Watch links to the exact completion while Ticket Watch keeps its activity link', () => {
  const session = { data: { actor: { id: 'sam', kind: 'human' } } }
  const at = '2026-11-26T12:00:00Z'
  const ticket = { id: 55, task_id: 8, task_key: 'T-8', task_title: 'Release plan',
    actor: 'Avery', label: 'Activity logged', note: 'A watched task changed.', at, action: 'log' }
  const goal = { ...ticket, id: 56, note: 'Completed the Review.',
    goal_outcome_href: '#task-T-8?view=goal&project=T&goal-event=56' }
  const rows = [ticket, goal].map(item => ({
    key: `watched:${item.id}`, id: item.id, type: 'watched', kind: 'watched', state: 'open', at, item,
  }))
  fixture.resources = {}
  fixture.pages = {
    '/notifications/inbox': filters => ({ data: { items: filters.state === 'history' ? [] : rows } }),
  }
  const render = mode => {
    fixture.state = [mode]
    return renderToStaticMarkup(React.createElement(Notifications, { session, verified: true, project: 'T' }))
  }
  try {
    const compact = render('compact')
    assert.match(compact, /href="#task-T-8\?view=goal&amp;project=T&amp;goal-event=56"[^>]*>.*?Release plan/)
    assert.match(compact, /href="[^"]*inbox-event=55&amp;project=T"/)
    const verbose = render('verbose')
    assert.match(verbose, /href="#task-T-8\?view=goal&amp;project=T&amp;goal-event=56">View Goal outcome<\/a>/)
    assert.match(verbose, /href="#event-55-log">View activity<\/a>/)
    assert.doesNotMatch(verbose, /href="#event-56-log"/)
  } finally {
    delete fixture.pages['/notifications/inbox']
  }
})

test('an exact canceled request retains its reason and offers no recipient mutation', () => {
  const item = { id: 8, task_id: 1, sender: 'Avery', reason: 'The sample window changed.',
    raised_at: '2026-11-26T16:00:00Z', canceled_at: '2026-11-26T17:00:00Z',
    remind_on: '2026-11-30', links: [] }
  for (const intent of ['ask', 'fyi']) {
    fixture.pages = { '/notifications/requests': { data: { items: [{ ...item, intent }] } } }
    const markup = renderToStaticMarkup(React.createElement(AttentionRequests, { taskId: 1, requestId: '8' }))
    assert.match(markup, /The sample window changed/)
    assert.match(markup, /Canceled by sender <span class="relative-time"><button[^>]+aria-describedby="([^"]+)"><time datetime="2026-11-26T17:00:00Z">[^<]+<\/time><\/button><span id="\1" hidden=""/i)
    assert.doesNotMatch(markup, /Mark read|Mark handled|2026-11-30|Unanswered/)
  }
})

test('recipient handling after sender cancellation shows the canceled receipt rather than a read receipt', () => {
  const item = { id: 8, task_id: 1, sender: 'Avery', reason: 'The sample window changed.',
    raised_at: '2026-11-26T16:00:00Z', canceled_at: '2026-11-26T17:00:00Z',
    intent: 'fyi', links: [] }
  const receipt = { id: 8, status: 'canceled', canceled_at: item.canceled_at }
  fixture.state = ['open', null, { receipt, kind: 'fyi' }, [8]]
  fixture.pages = { '/notifications/requests': { data: { items: [item] } } }
  const markup = renderToStaticMarkup(React.createElement(AttentionRequests, { taskId: 1, requestId: '8' }))
  assert.match(markup, /Request 8 canceled by sender/)
  assert.match(markup, /The sample window changed/)
  assert.doesNotMatch(markup, /marked read|Mark read/)
})

test('Inbox History distinguishes canceled, handled and read messages', () => {
  const at = '2026-11-26T17:00:00Z'
  const item = { id: 1, task_id: 1, task_key: 'T-1', task_title: 'Check the sample', sender: 'Avery' }
  fixture.state = ['verbose']
  fixture.resources = {}
  fixture.pages = { '/notifications/inbox': ({ state }) => {
    if (state === 'active') return { data: { items: [] } }
    assert.equal(state, 'history')
    return { data: { items: [
      { key: 'request:8', kind: 'request', id: 8, type: 'question', state, at, receipt: { status: 'canceled' },
        item: { ...item, reason: 'The obsolete request.' } },
      { key: 'request:9', kind: 'request', id: 9, type: 'question', state, at, receipt: { status: 'handled' },
        item: { ...item, reason: 'The completed request.' } },
      { key: 'request:10', kind: 'request', id: 10, type: 'fyi', state, at, receipt: { status: 'read' },
        item: { ...item, reason: 'The read message.' } },
    ] } }
  } }
  const markup = renderToStaticMarkup(React.createElement(Notifications, {
    session: { data: { actor: { kind: 'human', id: 'Sam' } } }, verified: true, fragment: 'notifications?state=history',
  }))
  assert.match(markup, />Canceled<\/span>.*The obsolete request\./)
  assert.match(markup, />Handled<\/span>.*The completed request\./)
  assert.match(markup, />Read<\/span>.*The read message\./)
  assert.doesNotMatch(markup, /aria-label="Mark read"|aria-label="Defer"|<span>Answer<\/span><\/a>/)
})

test('a linked decision keeps the requested event through sign-in and never answers a replacement', () => {
  const session = { data: { actor: { id: 'sam', kind: 'human' } } }
  const original = { id: 7, key: 'T-7', event_id: 41, decision_request_id: 41, state: 'human_review',
    waiting_on: 'sam', note: 'Original question', context: { choices: ['CSV'] }, links: [] }
  const replacement = { ...original, event_id: 45, decision_request_id: 45, note: 'Replacement question' }
  const path = '/tasks/T-7/decision/41?history=true'
  const render = (task, currentSession = session) => renderToStaticMarkup(React.createElement(LinkedDecision, {
    ticket: 'T-7', requestId: '41', task, session: currentSession,
  }))
  fixture.state = []
  fixture.resources = { [path]: { data: { status: 'open', answer: null } } }
  assert.match(render(original), /Original question.*>Reply</)
  assert.doesNotMatch(render(replacement), /Replacement question|>Reply</)
  fixture.resources[path] = { data: { status: 'closed', answer: null } }
  assert.match(render(replacement), /closed elsewhere/)
  assert.doesNotMatch(render(replacement), /Replacement question|>Reply</)
  fixture.resources[path] = { data: { status: 'answered', answer: { event_id: 44, note: 'CSV' } } }
  assert.match(render(replacement), /Decision recorded.*event-44-log/)
  assert.doesNotMatch(render(replacement), /Edit answer/)
  fixture.resources[path] = { data: {
    status: 'answered', answer: { event_id: 44, note: 'CSV', generation: 1, can_edit: true },
    history: {
      question: { event_id: 41, note: 'Original question', choices: ['CSV'] },
      versions: { items: [], next_cursor: null },
    },
  } }
  assert.match(render(replacement), /Original question and options.*Original question.*Answer history.*Edit answer/)
  fixture.resources[path].data.answer.can_edit = false
  assert.doesNotMatch(render(replacement), /Edit answer/)
  fixture.resources[path] = { error: { status: 404 } }
  assert.match(render(replacement), /This decision request is unavailable/)
  const publicPath = '/tasks/T-7/decision/41'
  fixture.resources[publicPath] = { error: { status: 401 } }
  assert.match(render(replacement, { error: { status: 401 } }), /return_to=%2Ftickets%2FT-7%3Fdecision-request%3D41/)
  const portal = { data: { actor: { kind: 'portal' } } }
  assert.match(render(replacement, portal), /Sign in to open this decision/)
  fixture.resources[publicPath] = { data: { status: 'open', answer: null } }
  assert.match(render(original, portal), /Original question.*Decision options.*CSV/)
  assert.doesNotMatch(render(original, portal), />Reply</)
  assert.doesNotMatch(render(replacement, portal), /Replacement question/)
  fixture.resources[publicPath] = { data: { status: 'answered', answer: { event_id: 44, note: 'CSV' } } }
  assert.match(render(replacement, portal), /Decision recorded.*event-44-log/)
  assert.doesNotMatch(render(replacement, portal), /Edit answer|Answer history/)
})

test('Goals filters saved states and orders all visible goals by last activity', () => {
  const earlier = '2026-11-21T15:00:00Z'
  const later = '2026-11-22T15:00:00Z'
  const latest = '2026-11-23T15:00:00Z'
  const goal = (goal_id, state, last_activity_at, project = 'T') => ({
    goal_id, title: goal_id, project, owner: 'Avery', state, last_activity_at,
  })
  const items = [
    goal('G-completed-first', 'completed', later),
    goal('G-no-activity', 'open', null),
    goal('G-stopped-first', 'stopped', latest),
    goal('G-open-latest', 'open', later),
    goal('G-open-earlier', 'open', earlier),
    goal('G-completed-second', 'completed', earlier),
    goal('G-open-tied', 'open', earlier),
    goal('G-stopped-second', 'stopped', null, 'OPS'),
  ]
  fixture.resources = { '/goals?project=T': { data: { items } }, '/goals': { data: { items } } }
  const render = (status, project) => renderToStaticMarkup(React.createElement(Goals, {
    status, project, projects: [{ prefix: 'OPS', title: 'Operations' }],
  }))
  const listed = markup => [...markup.matchAll(/<a[^>]*class="goal-row-title"[^>]*>([^<]*)<\/a>/g)].map(match => match[1])
  const openGoals = ['G-open-latest', 'G-open-earlier', 'G-open-tied', 'G-no-activity']
  const completedGoals = ['G-completed-first', 'G-completed-second']
  const stoppedGoals = ['G-stopped-first', 'G-stopped-second']
  const open = render(null, 'T')
  assert.deepEqual(listed(open), openGoals)
  assert.match(open, /role="radio" aria-checked="true"[^>]*>Open<\/button>/)
  const all = render('all', 'T')
  assert.deepEqual(listed(all), ['G-stopped-first', 'G-completed-first', 'G-open-latest', 'G-open-earlier',
    'G-completed-second', 'G-open-tied', 'G-no-activity', 'G-stopped-second'])
  assert.match(all, /role="radio" aria-checked="true"[^>]*>All<\/button>/)
  assert.match(all, /href="#reports\?view=goals&amp;project=T&amp;goal=G-open-latest&amp;status=all"/)
  for (const [filter, label, expected] of [
    ['open', 'Open', openGoals], ['completed', 'Completed', completedGoals], ['stopped', 'Stopped', stoppedGoals],
  ]) {
    const markup = render(filter, 'T')
    assert.deepEqual(listed(markup), expected)
    assert.match(markup, new RegExp(`role="radio" aria-checked="true"[^>]*>${label}</button>`))
  }
  const allProjects = render('all')
  assert.match(allProjects, /href="#reports\?view=goals&amp;scope=all&amp;goal=G-open-latest&amp;status=all"/)
  assert.match(allProjects, /Updated.*Taskboard.*Operations/)
  fixture.resources['/goals?project=T'] = { data: { items: [items[0]] } }
  assert.match(render('stopped', 'T'), /role="status">No stopped goals in the selected projects\./)
})

test('Goal detail puts signed outcomes, paged Reviews and linked work inline', () => {
  const path = '/goals/G-1'
  const reviewsPath = path + '/reviews'
  const timezone = createTimeZoneFormatters('UTC')
  const at = '2026-11-21T15:00:00Z'
  const report = { event_id: 81, at, actor: 'raft:agent:00000000-0000-0000-0000-000000000028',
    actor_profile: { name: 'Avery', avatar_url: '/sample-avery.png' }, note: 'The **final report**',
    details: 'Reviewed the complete workload.', links: [{ label: 'Source document', url: 'https://example.test/report' }] }
  const completed = { key: 'final-review:G-1:S-1:2026-11-21T14:00:00Z', state: 'completed',
    due_at: '2026-11-21T14:00:00Z', completed_at: at, completed_event_id: 81, result: report }
  const pending = { key: 'review:pending', state: 'pending', due_at: '2026-11-20T15:00:00Z', result: null }
  const missed = { key: 'review:missed', state: 'missed', due_at: '2026-11-19T15:00:00Z',
    missed_at: '2026-11-20T15:00:00Z', result: null }
  const reviews = { items: [completed, pending], next_cursor: 'opaque-review-cursor' }
  const goal = {
    goal_id: 'G-1', title: 'Document the outcome', state: 'stopped', owner: 'Avery', project: 'T',
    owner_profile: { name: 'Avery', avatar_url: '/sample-avery.png' },
    description: 'Keep the **weekly exports** accurate.', completion_check: 'All exports reconcile.',
    can_edit: true, can_transfer_owner: true, can_add_relationships: true,
    relationships: [{ id: 5, direction: 'outgoing', kind: 'related_to', can_edit: true,
      target: { key: 'T-6', title: 'Published sample', record_kind: 'ticket', url: '#task-T-6' } }],
    outcome: { event_id: 82, at, actor: 'raft:human:00000000-0000-0000-0000-00000000002a',
      actor_profile: { name: 'Sam' }, note: 'Final goal decision: Stop.', report },
    reviews,
    schedules: [{ schedule_id: 'S-1', action: 'review', state: 'canceled', cadence: 'daily', local_time: '09:00' }],
    linked_work: [
      { ticket: 'T-7', title: 'Linked test', owner: 'Morgan', state: 'done', brief: 'Run the **signed** test.',
        outcome: { event_id: 90, at, actor: 'Morgan', note: 'Tests passed.' } },
      { ticket: 'T-8', title: 'Linked follow-up', owner: 'Blake', state: 'ready', brief: null, outcome: null,
        rollout_stages: [
          { display_name: 'West', resource_type: 'region', status: 'active' },
          { display_name: 'All phones', resource_type: 'device group', status: 'planned' },
        ] },
    ],
    runs: [{ key: 'advance:run', action: 'advance', started_at: at, started_event_id: 89 },
      { key: 'advance:missed', action: 'advance', missed_at: missed.missed_at },
      { key: completed.key, action: 'review', completed_at: at, final_report_decision: {
      report_event_id: 81, requested_event_id: 83, answered_event_id: 82, choice: 'Stop', choices: ['Continue', 'Stop'],
      state: 'answered', ticket: 'T-1',
    } }],
  }
  const render = () => renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: timezone },
    React.createElement(Goals, { project: 'T', goalId: 'G-1', revision: 4, signedIn: true })))
  fixture.state = []
  fixture.resourceReads = []
  fixture.resources = { [path]: { data: goal } }
  fixture.pages = { [reviewsPath]: (filters, { firstPage }) => {
    assert.deepEqual(filters, {})
    assert.equal(firstPage, reviews)
    return { data: { items: [...firstPage.items, missed], next_cursor: firstPage.next_cursor }, loadMore() {} }
  } }
  try {
    const markup = render()
    assert.deepEqual(fixture.resourceReads.filter(Boolean), [path])
    assert.match(markup, /Stopped.*Final outcome.*2026-11-21T15:00:00Z.*Sam.*Final goal decision: Stop\./)
    assert.match(markup, /Document the outcome.*Stopped.*src="\/sample-avery.png".*Taskboard.*Keep the <strong>weekly exports<\/strong> accurate\..*Final outcome/)
    assert.match(markup, /Completion check.*All exports reconcile/)
    assert.match(markup, /Final goal decision: Stop\..*<h3>Final Review report<\/h3>.*Avery.*href="#event-81-log">Final Review activity.*Reviewed the complete workload.*<h2>Reviews/)
    assert.doesNotMatch(markup, /raft:(human|agent):/)
    assert.match(markup, /Final Review · Completed.*Avery.*href="#event-81-log">Review activity.*<strong>final report<\/strong>.*Reviewed the complete workload.*Source document/)
    assert.match(markup, /href="#event-82-log">Recorded answer · Stop/)
    assert.match(markup, /Review · Pending.*Review · Missed.*<dt>Missed<\/dt>/)
    assert.match(markup, /aria-label="Load more reviews"/)
    assert.match(markup, /href="#task-T-7".*Linked test.*href="#task-T-8".*Linked follow-up/)
    assert.match(markup, /Linked follow-up.*aria-label="Rollout stages".*West · region · Active.*All phones · device group · Planned/)
    assert.equal((markup.match(/All phones/g) || []).length, 1)
    assert.match(markup, /Open graph/)
    assert.doesNotMatch(markup, /<details|<summary|Ticket description|Latest signed outcome|Tests passed|Linked work dependencies/)
    assert.match(markup, /href="#task-T-6"[^>]*>.*Published sample/)
    assert.doesNotMatch(markup, /Edit Goal|Add relationship|Transfer Goal ownership|Edit schedule/)
    assert.match(markup, /<h2[^>]*>Relationships.*>Linked work<.*Final outcome.*<h2>Reviews.*<h2>Schedules.*<h2>Run history<\/h2>/)
    assert.match(markup, /aria-label="Nov 20, 2026, 0 goal runs"[^>]*><span>[^<]+<\/span><time dateTime="2026-11-20">11\/20<\/time><strong>–<\/strong>/)
    assert.match(markup, /aria-label="Nov 21, 2026, 2 goal runs"[^>]*><span>[^<]+<\/span><time dateTime="2026-11-21">11\/21<\/time><strong>2<\/strong>/)
    assert.match(markup, /Run history.*event-89-log/)
    assert.equal((markup.match(/Final Review · Completed/g) || []).length, 1)

    fixture.pages = { [reviewsPath]: { data: reviews, error: { status: 404, message: 'Not found' } } }
    const restricted = render()
    assert.match(restricted, /Unable to load goal reviews/)
    assert.doesNotMatch(restricted, /Review · Completed|Load more reviews/)

    fixture.resources[path].data = { ...goal, reviews: undefined,
      outcome: { ...goal.outcome, report: { event_id: goal.outcome.event_id, note: 'Duplicate report' } } }
    assert.doesNotMatch(render(), /Final Review report|Duplicate report/)
  } finally {
    delete fixture.resourceReads
    delete fixture.resources[path]
    delete fixture.pages[reviewsPath]
  }
})

test('Goal detail keeps legacy run evidence and does not guess a missing final outcome', () => {
  const path = '/goals/G-1'
  fixture.state = []
  fixture.resources = { [path]: { data: {
    title: 'Old goal', state: 'completed', project: 'T', schedules: [], legacy_ticket: 'T-1',
    linked_work: [{ ticket: 'T-7', title: 'Old ticket', state: 'done' }],
    runs: [{ key: 'review:T-1:2026-11-21', action: 'review',
      completed_at: '2026-11-21T15:00:00Z', completed_event_id: 81 }],
  } } }
  try {
    const render = () => renderToStaticMarkup(React.createElement(Goals, { project: 'T', goalId: 'G-1' }))
    const markup = render()
    assert.match(markup, /Completed.*No signed final outcome is available/)
    assert.match(markup, /href="#task-T-1">Original goal ticket · T-1/)
    assert.match(markup, /Run history.*Review.*href="#event-81-log"/)
    assert.doesNotMatch(markup, /aria-label="Goal review history"|Details for T-7/)
    fixture.resources[path].data.state = 'open'
    assert.doesNotMatch(render(), /No final outcome yet/)
    fixture.resources[path].data.outcome = null
    assert.match(render(), /Open.*No final outcome yet/)
  } finally {
    delete fixture.resources[path]
  }
})

test('Goal detail summarizes idle Advance once under Schedules', () => {
  const path = '/goals/G-1'
  const criterion = 'Verify **two samples**.'
  const goal = {
    goal_id: 'G-1', title: 'Check the sample', state: 'open', project: 'T',
    idle_advance: { enabled: true, criterion },
  }
  function render(extra) {
    fixture.state = []
    fixture.resources = { [path]: { data: { ...goal, ...extra } } }
    return renderToStaticMarkup(React.createElement(Goals, { project: 'T', goalId: 'G-1' }))
  }
  function schedulingContext(markup) {
    const [, primary, context] = markup.match(/(.*)<aside[^>]*aria-label="Goal scheduling and runs">(.*?)<\/aside>/s)
    assert.doesNotMatch(primary, /When Inbox is clear, keep exploring|two samples/)
    assert.doesNotMatch(context, /<h2>Exploration<\/h2>|<h2>Advance when idle<\/h2>/)
    return context
  }
  try {
    const legacy = schedulingContext(render({ legacy_ticket: 'T-1' }))
    assert.match(legacy, /<h2>Schedules<\/h2>.*Keep exploring until.*Verify <strong>two samples<\/strong>/s)

    const native = schedulingContext(render({}))
    assert.match(native, /<h2>Schedules<\/h2>.*Keep exploring until.*Verify <strong>two samples<\/strong>/s)

    const scheduled = schedulingContext(render({
      legacy_ticket: 'T-1',
      work_setup: { advance_mode: 'idle', stopping_criterion: criterion },
      schedules: [{ schedule_id: 'S-1', action: 'review', state: 'active', cadence: 'daily', local_time: '09:00' }],
    }))
    assert.match(scheduled, /<h2>Schedules<\/h2>.*Keep exploring until.*Verify <strong>two samples<\/strong>/s)
    assert.equal((scheduled.match(/two samples/g) || []).length, 1)
  } finally {
    delete fixture.resources[path]
  }
})

test('Goals keeps a stopped Goal inactive and shows scoped assessment notes in both sessions', () => {
  const goal = { goal_id: 'G-1', title: 'Review the Goal', project: 'T', state: 'stopped', owner: 'Avery',
    advance_mode: null, idle_advance: { enabled: true }, assessment: {
      at: '2026-12-09T18:00:00Z', event_id: 29, source: 'on_demand', reason: 'Assessment rationale.',
    } }
  fixture.state = []
  fixture.resources = { '/goals?project=T': { data: { items: [goal] } } }
  const render = signedIn => renderToStaticMarkup(React.createElement(Goals, { project: 'T', status: 'all', signedIn }))
  const signed = render(true)
  const portal = render(false)
  for (const markup of [signed, portal]) {
    assert.doesNotMatch(markup, /Keep exploring/)
    assert.match(markup, /href="#event-29-log"[^>]*>Assessed /)
    assert.match(markup, /Assessment rationale\./)
  }
})

test('Goals filter owners and carry the signed activity into the matching goal detail', () => {
  const lastCheck = '2026-11-22T14:30:00Z'
  const standing = {
    key: 'T-42', owner: 'Avery', kind: 'standing', summary: 'Improve handoffs',
    starts: 2, completed_checks: 1, last_completed_at: lastCheck, idle_offers: null,
    outcomes: [{ id: 28, at: lastCheck, note: 'No issue found.' }],
  }
  const dated = {
    key: 'T-43', owner: 'Blake', kind: 'milestone', summary: 'Review the launch checklist',
    deadline: '2020-12-01', starts: 1, completed_checks: 1, last_completed_at: lastCheck,
    idle_offers: 0, outcomes: [{ id: 29, at: lastCheck, note: 'Checklist reviewed.' }],
  }
  const record = ({ key, owner, summary, deadline }) => ({
    goal_id: key.replace('T-', 'G-'), ticket: key, legacy_ticket: key, owner, state: 'open', project: 'T', title: summary, deadline,
  })
  const standingRecord = record(standing)
  const datedRecord = record(dated)
  fixture.state = []
  fixture.resources = {
    '/goals?project=T': { data: { items: [standingRecord, datedRecord] } },
    '/goals/G-42': { data: standingRecord },
    '/goals/G-43': { data: datedRecord },
    '/tasks/T-42/goal': { data: standingRecord },
    '/reports/goal-activity?project=T': { data: { items: [standing, dated] } },
    '/reports/goal-activity?project=T&owner=Avery&watching=true': { data: { items: [] } },
  }
  const render = props => renderToStaticMarkup(React.createElement(Goals, { project: 'T', ...props }))
  const owned = render({ agent: 'Avery' })
  assert.match(owned, /aria-label="Agent · Avery"/)
  assert.match(owned, /href="#task-T-42\?view=goal&amp;project=T&amp;agent=Avery">Improve handoffs/)
  assert.doesNotMatch(owned, /#task-T-43\?view=goal/)
  const original = render({ agent: 'Avery', legacy: 'T-42' })
  assert.match(original, /Standing-goal offers<\/dt><dd>Unmeasured/)
  assert.match(original, /Completed checks<\/dt><dd>1/)
  assert.match(original, /href="#event-28-log"><time dateTime="2026-11-22T14:30:00Z"/)
  assert.match(original, /No issue found/)
  assert.match(original, /href="#reports\?view=goals&amp;project=T&amp;agent=Avery"[^>]*>.*?<span>Back to Goals<\/span>/)
  assert.doesNotMatch(render({ goalId: 'G-43' }), /Standing-goal offers<\/dt>|href="#event-28-log"/)
  assert.doesNotMatch(render({ agent: 'Avery', from: 'watching', goalId: 'G-42' }), /Improve handoffs|No issue found/)
  fixture.resources['/reports/goal-activity?project=T'].data.items[0] = { ...standing, idle_offers: 0 }
  assert.match(render({ goalId: 'G-42' }), /Standing-goal offers<\/dt><dd>0/)
})

test('Goals shows scoped recent activity to signed-in and portal readers', () => {
  const goal = { goal_id: 'G-42', ticket: 'T-42', project: 'T', state: 'open', owner: 'Avery', title: 'Improve handoffs' }
  const recent = { kind: 'review', goal_id: goal.goal_id, event_id: 28, title: goal.title, note: 'The shared handoff passed.' }
  const stopped = { kind: 'state', state: 'stopped', goal_id: goal.goal_id, event_id: null, title: goal.title }
  fixture.state = []
  fixture.resources = {
    '/goals?project=T': { data: { items: [goal] } },
    '/reports/goal-activity?project=T&include_recent=true&limit=20': { data: { items: [], recent_activity: [recent, stopped] } },
  }
  for (const signedIn of [true, false]) {
    const markup = renderToStaticMarkup(React.createElement(Goals, { project: 'T', signedIn }))
    assert.match(markup, /Recent Goal activity/)
    assert.match(markup, /href="#task-T-42\?view=goal&amp;project=T&amp;goal-event=28"/)
    assert.match(markup, /class="activity-result"><a href="#task-T-42\?view=goal&amp;project=T">Improve handoffs<\/a>/)
    assert.match(markup, /The shared handoff passed\./)
  }
})

test('Goals uses Pending Done ahead of normal health states and keeps the saved open state', () => {
  const pending = { goal_id: 'G-7', title: 'Pending review outcome', state: 'open', project: 'T', owner: 'Avery',
    deadline: '2026-11-21', deadline_missed: true, health_status: 'pending_done', latest_review: null, schedules: [] }
  fixture.state = []
  fixture.resources = {
    '/goals?project=T': { data: { items: [{
      goal_id: 'G-6', title: 'Previously reviewed outcome', state: 'open', project: 'T', owner: 'Avery',
      health_status: 'overdue',
    }, pending] } },
    '/goals/G-7': { data: pending },
  }
  const render = props => renderToStaticMarkup(React.createElement(Goals, { project: 'T', signedIn: true, ...props }))
  const list = render({ sort: 'health' })
  assert.match(list, /Pending review outcome.*data-status="pending_done">Pending Done<\/strong>.*Previously reviewed outcome/s)
  const detail = render({ goalId: 'G-7' })
  assert.match(detail, /<strong>Open<\/strong>.*<time dateTime="2026-11-21">2026-11-21<\/time>/s)
  assert.match(detail, /Goal health.*data-status="pending_done">Pending Done<\/strong>/s)
  for (const markup of [list, detail]) {
    assert.match(markup, /The Goal owner still needs to review the outcome\./)
    assert.doesNotMatch(markup, /Deadline missed/)
  }
  assert.doesNotMatch(detail, /Overdue/)
})

test('Activity Wake rows keep a Ready trigger distinct from a recorded wake', () => {
  const item = {
    id: 91, task: 'T-23', task_id: 23, recipient: 'Avery', kind: 'wake',
    source_at: '2026-11-26T12:00:00Z', trigger: 'transfer', cue: 'T-23 became Ready for this agent.',
  }
  fixture.state = []
  fixture.pages = { '/activity': { data: { items: [item] } } }
  fixture.resources = {}
  const markup = renderToStaticMarkup(React.createElement(WorkLog, { fragment: 'activity?action=wake', project: 'T' }))
  assert.match(markup, /Wake for Avery/)
  assert.match(markup, /T-23 became Ready/)
  assert.match(markup, /href="#event-91-log">Source activity/)
  assert.match(markup, /The sender has no dispatch record for this event/)
  assert.doesNotMatch(markup, /<dt>|Unknown|Not observed|Significant events/)
})

test('a signed-out Wake activity link returns to the selected scope, agent and wake mode', () => {
  const filters = 'project=T&actor=Avery&action=wake'
  const signIn = /href="([^"]+)">Sign in with Raft to view (?:wake diagnostics|pending notification diagnostics|goal wake receipts)/
  function render(params, status) {
    fixture.state = []
    fixture.resources = {}
    fixture.pages = { '/activity': { error: { status, message: 'Unable to read records.' } } }
    return renderToStaticMarkup(React.createElement(WorkLog, { fragment: `activity?${params}`, project: 'T' }))
  }
  for (const mode of ['', '&wake_status=pending', '&wake_status=goals', '&wake_status=all']) {
    const params = filters + mode
    const markup = render(params, 401)
    const href = markup.match(signIn)?.[1]
    assert.ok(href, `Missing sign-in action for ${params}`)
    assert.equal(new URL(href, 'https://example.test/tasks/').searchParams.get('return_to'), `/activity?${params}`)
    assert.doesNotMatch(markup, />Retry<\/button>/)
  }
  for (const markup of [render(filters, 503), render('project=T', 401)]) {
    assert.match(markup, />Retry<\/button>/)
    assert.doesNotMatch(markup, signIn)
  }
})

test('agent reports show one actor-filtered Outcomes list, with scoped history and no wake reads', () => {
  const owner = 'agent:Avery'
  for (const [allProjects, scope] of [[false, 'project=T'], [true, 'scope=all']]) {
    fixture.state = []
    fixture.resources = {}
    fixture.resourceReads = []
    fixture.pages = {
      '/activity': () => assert.fail('Mounted a second activity or wake feed'),
      '/outcomes': (filters, options) => {
        assert.equal(filters.actor, owner)
        assert.equal(filters.dri, undefined)
        assert.equal(filters.order, 'newest')
        assert.equal(options.limit, 100)
        assert.equal(filters[allProjects ? 'scope' : 'project'], allProjects ? 'all' : 'T')
        return { data: { items: [{ ...selected, actor: owner, action: 'done', task_key: 'T-1',
          peer_request_outcome: { result: { ...selected, id: 17, headline: 'Delivered sample.' } },
        }], next_cursor: 'next' } }
      },
    }
    const render = section => renderToStaticMarkup(React.createElement(AssigneePage, {
      owner, project: 'T', allProjects, section,
      profileResource: { data: { profile: { kind: 'agent', name: 'Avery' }, pending_reports: [] } },
    }))
    const markup = render()
    assert.match(markup, /id="outcomes-title" tabindex="-1">Outcomes<\/h2>/)
    assert.match(markup, /outcome-compact.*Delivered sample\..*Acknowledged/)
    assert.doesNotMatch(markup, /What was done|Recent outcomes|Wake diagnostics|assignee-wake-history|Load more outcomes/)
    assert.ok(markup.includes('href="#activity?actor=agent%3AAvery&amp;action=outcome&amp;detail=outcomes&amp;' + scope + '"'))
    const path = fixture.resourceReads.find(path => path?.startsWith('/outcomes/days?'))
    assert.ok(path.includes('actor=agent%3AAvery') && path.includes(scope) && path.includes('week_days=31'))
    assert.ok(render('assignee-wake-history').includes('href="#activity?action=wake&amp;wake_status=all&amp;actor=agent%3AAvery&amp;' + scope + '"'))
    delete fixture.resourceReads
  }
})

test('all wake types use one scoped history with exact stalled evidence', () => {
  const at = '2026-11-26T12:00:00Z'
  const base = { task: 'T-23', task_id: 23, recipient: 'Avery', kind: 'wake', source_at: at }
  fixture.state = []
  fixture.resources = {}
  fixture.pages = { '/activity': filters => {
    assert.deepEqual(filters, { project: 'T', actor: 'avery', action: 'wake', detail: 'all', wake_status: 'all' })
    return { data: { items: [
      { ...base, id: 'batch:91', reason: 'in_progress', source_event_id: 91, acceptance: 'accepted',
        acceptance_at: at, carrier: 'raft_app', request_acknowledgment: { id: 92, at } },
      { ...base, id: 'review:23', reason: 'goal_review', acceptance: 'accepted', acceptance_at: at },
      { ...base, id: 'explore:23', reason: 'goal_explore', goal_outcome: { id: 93, at } },
      { ...base, id: 89, reason: 'ready' },
    ] } }
  } }
  const markup = renderToStaticMarkup(React.createElement(WorkLog, {
    fragment: 'activity?action=wake&actor=avery&project=T&wake_status=all', project: 'T',
  }))
  assert.match(markup, /<h1 id="activity">Wake diagnostics<\/h1>/)
  assert.match(markup, /Stalled In progress<\/p>/)
  assert.match(markup, /href="#event-91-log">Source activity/)
  assert.match(markup, /href="#event-92-log">Acknowledgment activity/)
  assert.match(markup, /href="#event-93-log">Outcome activity/)
  assert.match(markup, /Scheduled goal review<\/p>/)
  assert.match(markup, /Explore<\/p>/)
  assert.match(markup, /Ready assignment<\/p>/)
  assert.match(markup, /Accepted · Delivery unconfirmed/)
  assert.doesNotMatch(markup, /event-batch:91|<span>Delivered<\/span>/)
})

test('portal delivery links preserve the recipient without opening personal or shared asks', () => {
  function render(fragment, kind) {
    fixture.state = []
    fixture.resources = {}
    fixture.pages = {
      '/notifications/inbox': () => assert.fail('Personal Inbox mounted'),
      '/notifications/asks': () => assert.fail('Shared asks mounted'),
      '/notifications/app-deliveries': filters => {
        assert.deepEqual(filters, { project: 'T', recipient: 'Avery' })
        return { data: { items: [] } }
      },
    }
    const session = { data: { actor: kind && { kind }, sign_in_available: true, capabilities: { team_asks: true } } }
    return renderToStaticMarkup(React.createElement(Notifications, { session, verified: false, fragment, project: 'T' }))
  }
  for (const route of ['notifications', 'inbox']) {
    const history = route + '?delivery-view=history&recipient=%20Avery%20&type=question&audience=team'
    const portal = render(history, 'portal')
    assert.match(portal, /App delivery history/)
    assert.match(portal, /actor=Avery&amp;project=T/)
    assert.doesNotMatch(portal, /Team asks|Sign in with Raft to view your inbox/)
    assert.match(render(history), /Sign in with Raft to view your inbox/)
    assert.match(render(history + '&view=all-asks', 'portal'), /Sign in with Raft to view all asks/)
  }
  assert.match(render('notifications-log?status=invalid', 'portal'), /Sign in with Raft to view your inbox/)
})

test('Project log retains the last signed empty state during refresh', () => {
  const empty = { data: { items: [], agent_options: [], has_receipts: false } }
  const failed = { error: Object.assign(Error('Try again later.'), { status: 503 }) }
  const session = { data: { actor: { id: 'Sam', kind: 'human' } } }
  const message = /No notification receipts have been recorded for this project/
  function render(page) {
    fixture.state = []
    fixture.pages = { '/notifications/log': page }
    fixture.resources = {}
    return renderToStaticMarkup(React.createElement(Notifications, {
      session, verified: true, fragment: 'notifications-log?project=T',
    }))
  }

  const agent_options = [
    { id: '10000000-0000-4000-8000-000000000000', name: 'Avery', avatar_url: '/avatar/avery' },
    { id: '20000000-0000-4000-8000-000000000000', name: 'Blake' },
  ]
  const picker = render({ data: { items: [], agent_options } })
  assert.match(picker, /aria-label="Agent · All agents".*src="\/avatar\/avery".*Avery.*initials.*Blake/)
  assert.match(render({ pending: true }), /aria-label="Agent · All agents"/)
  assert.match(render(empty), message)
  assert.match(render({ ...empty, pending: true }), message)
  assert.doesNotMatch(render({ pending: true }), message)
  for (const page of [failed, { ...empty, ...failed }]) {
    const failure = render(page)
    assert.match(failure, /Unable to load project notifications\. Try again later\./)
    assert.match(failure, />Retry<\/button>/)
    assert.doesNotMatch(failure, message)
  }

  const items = [{ id: 17, kind: 'ready', recipient: 'Avery', task_id: 5, task: 'T-5', status: 'unknown' }]
  const cachedRows = render({ data: { items }, ...failed })
  assert.match(cachedRows, /Ready notice for Avery/)
  assert.match(cachedRows, />Retry<\/button>/)
})

test('profile renders two dated milestones and keeps the standing edit date-free', () => {
  const milestones = [
    { summary: 'Review the cutover', ticket: 'COURSE-8', deadline: '2026-11-28', tickets: [{ id: 42, key: 'T-42', title: 'Cutover' }] },
    { summary: 'Verify the import', deadline: '2026-12-03', tickets: [{ id: 43, key: 'T-43', title: 'Import' }] },
  ]
  fixture.state = []
  const profile = renderToStaticMarkup(React.createElement(DriMilestones, { milestones, project: 'T', editable: true }))
  assert.match(profile, /Review the cutover.*2026-11-28.*href="#task-42".*Verify the import.*2026-12-03.*href="#task-43"/)
  assert.match(profile, /<h3><a href="#task-COURSE-8">Review the cutover<\/a><\/h3>/)
  assert.match(profile, /<h3>Verify the import<\/h3>/)
  assert.match(profile, /Add milestone/)
  fixture.state = ['Verify the import']
  const edit = renderToStaticMarkup(React.createElement(DriMilestones, { milestones, project: 'T', editable: true }))
  assert.match(edit, /Milestone name.*value="Verify the import".*Deadline.*value="2026-12-03".*value="T-43"/)
  fixture.state = [true]
  const standing = renderToStaticMarkup(React.createElement(DriGoal, { standing: true, project: 'T', editable: true }))
  assert.match(standing, /Standing goal.*Save goal/)
  assert.doesNotMatch(standing, /type="date"|Related task IDs/)
})

test('profile honors the signed Pending Done deadline status and preserves the date-only fallback', () => {
  const dated = { summary: 'Review the cutover', deadline: '2020-11-28', tickets: [] }
  function render(healthStatus) {
    fixture.state = []
    return renderToStaticMarkup(React.createElement(DriGoal, {
      goal: { ...dated, health_status: healthStatus }, project: 'T',
    }))
  }
  const pending = render('pending_done')
  assert.match(pending, /Deadline .*<time dateTime="2020-11-28">2020-11-28<\/time>.*Pending Done.*The Goal owner still needs to review the outcome\./)
  assert.doesNotMatch(pending, /Overdue/)
  const fallback = render(undefined)
  assert.match(fallback, /<strong>Overdue<\/strong>/)
  assert.doesNotMatch(fallback, /Pending Done/)
})

test('standing goal summaries link the canonical ticket and preserve a legacy text fallback', () => {
  const summary = 'Keep handoffs clear'
  const render = (goal, editable, project) => {
    fixture.state = []
    return renderToStaticMarkup(React.createElement(DriGoal, { standing: true, goal, editable, project }))
  }
  assert.match(render({ summary, ticket: 'T-42' }, true, 'T'), /Edit standing goal.*href="#task-T-42">Keep handoffs clear<\/a>/)
  const viewOnly = render({ summary, ticket: 'COURSE-42' }, false, 'COURSE')
  assert.match(viewOnly, /href="#task-COURSE-42">Keep handoffs clear<\/a>/)
  assert.doesNotMatch(viewOnly, /<button/)
  assert.match(render({ summary }, false, 'T'), /<p>Keep handoffs clear<\/p>/)
  assert.match(render(null, true, 'T'), /Set standing goal.*No goal set\./)
})

test('goal editors show the project title guidance and submit longer names intact', async () => {
  const project = 'COURSE'
  const title = 'Make the release evidence easy to find in every supported project view'
  const props = { goal: { summary: 'Improve evidence' }, standing: true, project, editable: true, onChanged() {} }
  fixture.resources = { '/projects/COURSE/field-guidance': { data: { fields: {
    title: { guidance: 'Describe the outcome.', where: 'Ticket headings and queue rows.', example: 'Verify the phone view.',
      format: 'Inline Markdown.' },
  } } } }
  fixture.state = [true, title]
  const markup = renderToStaticMarkup(React.createElement(DriGoal, props))
  assert.match(markup, /<label>Standing goal<input[^>]+aria-describedby="([^"]+)"[^>]*\/><\/label>.*Describe the outcome\..*Plain text\. Markdown and Mermaid are displayed as written\./)
  assert.doesNotMatch(markup, /Inline Markdown|Ticket headings and queue rows/)
  assert.match(markup, /<button>Save goal<\/button>/)

  const sent = []
  fixture.request = async (path, options) => sent.push({ path, ...options })
  try {
    fixture.state = [true]
    const editor = React.Children.toArray(DriGoal(props).props.children).find(child => child.props?.mode === 'standing-goal')
    fixture.state = [title, '', '', false, null]
    fixture.directIds = ['goal-links', 'goal-title-guidance']
    const form = editor.type(editor.props)
    form.props.onSubmit({ preventDefault() {} })
    assert.deepEqual(sent, [{ path: '/profile/standing-goal?project=COURSE', method: 'PATCH',
      body: { summary: title, keep_exploring: false } }])
  } finally {
    delete fixture.directIds
    delete fixture.request
  }
})

test('dated goal Settings saves the exploration mode with its deadline', async () => {
  const date = '2030-04-10'
  const goal = { summary: 'Publish the sample', deadline: date, tickets: [],
    keep_exploring: true, stopping_criterion: 'two samples are verified' }
  const props = { project: 'T', goal, editable: true, onChanged() {} }
  fixture.state = [true]
  const markup = renderToStaticMarkup(React.createElement(DriGoal, props))
  assert.match(markup, /When Inbox is clear, keep exploring\. Stop when two samples are verified/)
  assert.match(markup, /When Inbox is clear, keep exploring/)
  assert.match(markup, /Stop when <input[^>]+required/)

  const sent = []
  fixture.request = async (path, options) => sent.push({ path, ...options })
  try {
    fixture.state = [true]
    const editor = React.Children.toArray(DriGoal(props).props.children).find(child => child.props?.mode === 'goal')
    fixture.state = [goal.summary, date, '', false, null, true, goal.stopping_criterion]
    fixture.directIds = ['goal-links', 'goal-title-guidance']
    editor.type(editor.props).props.onSubmit({ preventDefault() {} })
    assert.deepEqual(sent, [{ path: '/profile/goal?project=T', method: 'PATCH', body: { goal } }])
  } finally {
    delete fixture.directIds
    delete fixture.request
  }
})

test('fresh browser Goals default to Advance and Review and keep explicit Review only and exploration', () => {
  const title = 'Improve the handoff'
  const deadline = '2030-04-10'
  const criterion = 'Verify two handoffs.'
  const formState = [title, deadline, '', false, null]
  const sent = []
  fixture.request = async (path, options) => sent.push({ path, ...options })
  try {
    for (const mode of ['standing-goal', 'goal', 'milestone']) {
      const props = { project: 'T', mode, onSaved() {} }
      const render = (...state) => {
        fixture.state = [...formState, ...state]
        return renderToStaticMarkup(React.createElement(GoalForm, props))
      }
      const submit = (...state) => {
        fixture.state = [...formState, ...state]
        fixture.directIds = ['goal-links', 'goal-title-guidance']
        GoalForm(props).props.onSubmit({ preventDefault() {} })
        return sent.pop()
      }
      const request = options => ({
        path: `/profile/${mode}?project=T`,
        method: 'PATCH',
        body: options,
      })
      const value = (exploration, setup) => ({
        ...(mode === 'standing-goal' ? { summary: title, ...exploration }
          : { goal: { summary: title, deadline, tickets: [], ...exploration } }),
        ...(setup && { work_setup: setup }),
      })

      const defaultView = render()
      assert.match(defaultView, /Goal schedule<select[^>]+aria-describedby="([^"]+)"[^>]*><option value="advance" selected="">Advance and Review/)
      assert.match(defaultView, /The Goal owner advances and reviews in the same scheduled run/)
      assert.deepEqual(submit(), request(value({ keep_exploring: false }, { advance_mode: 'with_review' })))

      const reviewOnly = [false, '', true]
      const reviewView = render(...reviewOnly)
      assert.match(reviewView, /<option value="review" selected="">Review only/)
      assert.match(reviewView, /The Goal owner reviews\. For a shared outcome, assign linked tickets to contributors/)
      assert.match(reviewView, /data-reload-blocked="true"/)
      assert.deepEqual(submit(...reviewOnly), request(value({ keep_exploring: false }, { advance_mode: null })))

      const keepExploring = [true, criterion]
      assert.doesNotMatch(render(...keepExploring), /Goal schedule<select/)
      assert.deepEqual(submit(...keepExploring), request(value({ keep_exploring: true, stopping_criterion: criterion })))
    }
  } finally {
    delete fixture.directIds
    delete fixture.request
  }
  fixture.state = []
  const savedReviewOnly = { summary: title, deadline, tickets: [], work_setup: { advance_mode: null } }
  const detail = renderToStaticMarkup(React.createElement(DriGoal, { goal: savedReviewOnly, project: 'T' }))
  assert.match(detail, /Review only\./)
  assert.doesNotMatch(detail, /Explore once per day/)
})

test('standing Goal forms create explicitly and edit or retire the selected ticket', async () => {
  const goal = { ticket: 'T-42', summary: 'Keep handoffs clear', work_setup: { advance_mode: null } }
  const title = 'Check the handoff every week'
  const form = value => {
    fixture.state = [title]
    fixture.directIds = ['goal-links', 'goal-title-guidance']
    return GoalForm({ goal: value, project: 'T', mode: 'standing-goal', explicitStanding: true, onSaved() {} })
  }
  const writes = []
  fixture.request = async (path, options) => writes.push({ path, ...options })
  try {
    form(null).props.onSubmit({ preventDefault() {} })
    form(goal).props.onSubmit({ preventDefault() {} })
    const actions = React.Children.toArray(form(goal).props.children).find(child => child.props.className === 'dri-goal-actions')
    const retire = React.Children.toArray(actions.props.children).find(child => child.props.children === 'Retire goal')
    await retire.props.onClick()
    assert.deepEqual(writes, [
      { path: '/profile/standing-goal?project=T', method: 'PATCH', body: {
        summary: title, create: true, keep_exploring: false, work_setup: { advance_mode: 'with_review' },
      } },
      { path: '/profile/standing-goal?project=T', method: 'PATCH', body: { summary: title, ticket: 'T-42' } },
      { path: '/profile/standing-goal?project=T', method: 'PATCH', body: { summary: null, ticket: 'T-42' } },
    ])
  } finally {
    delete fixture.directIds
    delete fixture.request
  }
})

test('editing a configured Goal keeps the saved schedule outside the profile form', () => {
  const goal = {
    summary: 'Improve the handoff', deadline: '2030-04-10', tickets: [], ticket: 'T-9',
    keep_exploring: true, stopping_criterion: 'Verify two handoffs.', work_setup: { advance_mode: null },
  }
  const props = { goal, project: 'T', mode: 'goal', onSaved() {} }
  fixture.state = []
  const markup = renderToStaticMarkup(React.createElement(GoalForm, props))
  assert.match(markup, /href="#task-T-9\?view=goal[^"]*">View schedule on the Goal<\/a>/)
  assert.doesNotMatch(markup, /keep exploring|Stop when|Goal schedule<select/)
  const sent = []
  fixture.request = async (path, options) => sent.push({ path, ...options })
  try {
    fixture.state = ['Improve the second handoff']
    fixture.directIds = ['goal-links', 'goal-title-guidance']
    GoalForm(props).props.onSubmit({ preventDefault() {} })
    assert.deepEqual(sent, [{ path: '/profile/goal?project=T', method: 'PATCH',
      body: { goal: { summary: 'Improve the second handoff', deadline: goal.deadline, tickets: [] } } }])
  } finally {
    delete fixture.directIds
    delete fixture.request
  }
})

test('an event already in the activity list stays in the linked section with one current anchor', () => {
  const markup = renderLog([selected], { data: selected })
  assert.equal((markup.match(/id="event-18-log"/g) || []).length, 1)
  assert.match(markup, /<h2 id="linked-activity-heading">Linked event<\/h2>.*id="event-18-log"[^>]+aria-current="location"/)
  assert.doesNotMatch(renderLog([selected], { pending: true }), /id="event-18-log"/)
})

test('Progression links the next owner with a shared avatar or fallback', () => {
  const task = { key: 'T-1', id: 1, title: 'Verify results', state: 'in_progress', dri: 'Morgan',
    dri_profile: { name: 'Morgan', kind: 'agent', avatar_url: '/photo.png' } }
  fixture.resources = { '/tasks/1': { data: { task, checklist: [], sources: [], workers: [] } } }
  fixture.pages = { '/tasks/1/activity': { data: { items: [{ ...selected, action: 'add' }] } } }
  fixture.state = []
  const render = () => renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session: {}, progression: true }))
  assert.match(render(), /Next owner.*assignee-avatar agent-avatar.*src="\/photo.png".*href="[^"]*Morgan[^"]*">Morgan<\/a>/)
  task.waiting_on = 'Sam'
  task.waiting_profile = { name: 'Sam', kind: 'human' }
  assert.match(render(), /Next owner.*assignee-avatar initials.*href="[^"]*Sam[^"]*">Sam<\/a>/)
  task.waiting_on = task.dri = null
  assert.match(render(), /Next owner.*Unassigned/)
})

test('Progression keeps creation and each Explore result once, separate from Review and ordinary logs', () => {
  const created = { ...selected, id: 1, action: 'add', label: 'Created', note: 'Boilerplate instructions' }
  const explore = { ...selected, id: 2, action: 'log', context: { goal_occurrence: 'explore:T-1:2030-04-01' } }
  const review = { ...selected, id: 3, action: 'log', goal_review_completed: true, context: {} }
  const routine = { ...selected, id: 4, action: 'log', note: 'Goal Explore completed', context: {} }
  const rows = progressionRows([review, routine, explore, created, created, explore], 'Avery')
  assert.deepEqual(rows.map(row => row.label), ['Goal review', 'Goal Explore completed', 'Created'])
  const html = renderToStaticMarkup(React.createElement(EventRow, {
    event: created, ticketActivity: true, progression: true, milestoneLabel: 'Created',
  }))
  assert.match(html, /event-1-log.*<time.*Created.*ticket-event-actor/)
  assert.doesNotMatch(html, /Boilerplate instructions/)
})

test('Progression pairs visible blockers and owner follow-ups and separates merges from deployment', () => {
  const events = [
    ['wait', 'waiting'], ['log', 'waiting'], ['resume', 'in_progress'],
    ['log', 'in_progress', { ticket_feedback: { question: 'Which option?' } }],
    ['update', 'in_progress'], ['park', 'parked'], ['park', 'parked'], ['unpark', 'ready'],
    ['start', 'in_progress'], ['log', 'in_progress', { manual_review_result: {} }],
    ['log', 'in_progress', { work_kind: 'pull-merged' }],
    ['log', 'in_progress', { work_kind: 'release-released' }], ['done', 'done'], ['reopen', 'ready'],
  ].map(([action, state, context], i) => ({ id: i + 1, at: selected.at, actor: 'Avery', action, state, context }))
  const rows = progressionRows(events.reverse(), 'Avery')
  assert.deepEqual(rows.map(row => row.label), ['Reopened', 'Completed', 'Deployed', 'Merged', 'Review verdict',
    'Work started', 'Returned to Ready', 'Parked', 'Owner follow-up', 'Feedback', 'Resumed', 'Blocked'])
  assert.equal(rows.at(-2).source.id, 1)
  assert.equal(rows.at(-4).source.id, 4)
  assert.equal(progressionRows(events.slice(0, -1), 'Avery').at(-1).source, undefined)
})

test('Progression links the exact time before each result and leaves Activity unchanged', () => {
  const row = progression => renderToStaticMarkup(React.createElement(EventRow, {
    event: selected, ticketActivity: true, progression,
  }))
  const timeline = row(true)
  assert.match(timeline, /progression-dot.*<a [^>]*href="[^"]*event-18-log[^"]*"[^>]*><time[^>]*>[^<]+<\/time><\/a>.*activity-result/)
  assert.equal(timeline.split('<time ').length, 2)
  assert.doesNotMatch(row(false), /progression-dot/)
})

test('a scheduled return gives the transition its own headline and keeps the saved handoff in details', () => {
  const event = {
    ...selected, action: 'unpark', label: 'Returned to Ready', actor: 'Taskboard', headline: null,
    note: 'The sample merged. Check the mounted version.', context: { deferred_event_id: 17 },
    links: [{ label: 'Merge evidence', url: 'https://example.test/merge' }],
  }
  const ticket = renderToStaticMarkup(React.createElement(EventRow, { event, ticketActivity: true }))
  for (const markup of [ticket, renderLog([event], { data: event })]) {
    const [headline, handoff] = markup.split('<summary>Previous handoff</summary>')
    assert.match(headline, /Returned to Ready on schedule/)
    assert.doesNotMatch(headline, /The sample merged|Merge evidence/)
    assert.match(handoff, /The sample merged\. Check the mounted version\./)
    assert.match(handoff, /href="https:\/\/example\.test\/merge"/)
    assert.match(markup, /href="#event-18-log"/)
  }

  const manual = { ...event, actor: 'Morgan', context: {}, headline: 'Review the sample manually.' }
  const markup = renderToStaticMarkup(React.createElement(EventRow, { event: manual, ticketActivity: true }))
  assert.match(markup, /Review the sample manually\./)
  assert.doesNotMatch(markup, /on schedule|Previous handoff/)
})

test('the empty activity message waits for the linked event request', () => {
  assert.doesNotMatch(renderLog([], { pending: true }), /No activity to show|No matching activity/)
  assert.match(renderLog([], null), /No activity to show/)
  assert.match(renderLog([], null, 'event-18-log?actor=Taylor'), /No matching activity/)
})

test('more reports disappears when the last report loads', () => {
  const initial = [{
    run_id: 1, task_id: 1, task_title: 'Check the CSV', worker: 'Morgan',
    report: 'Found an empty header.', links: [],
  }]
  const later = { ...initial[0], run_id: 2, report: 'Checked the corrected rows.' }
  const props = { owner: 'Avery', name: 'Avery', initial, total: 2, cursor: 8 }
  fixture.state = []
  fixture.pages = {}
  const firstPage = renderToStaticMarkup(React.createElement(PendingReports, props))
  assert.match(firstPage, /aria-label="Load more reports for Avery"[^>]*>Load more<\/button>/)
  assert.match(firstPage, /<details class="report-details"><summary aria-label="Worker report and evidence for W-1">/)
  assert.match(firstPage, /Found an empty header\./)

  fixture.pages = { '/reports/pending': {
    data: { items: [...initial, later], next_cursor: null },
  } }
  const markup = renderToStaticMarkup(React.createElement(PendingReports, props))
  assert.match(markup, /<details class="report-details"><summary aria-label="Worker report and evidence for W-2">/)
  assert.match(markup, /Checked the corrected rows\./)
  assert.match(markup, /Found an empty header\./)
  assert.doesNotMatch(markup, /aria-label="Load more reports for Avery"/)
})

test('project-scoped report pagination retains prefixed task links', () => {
  const first = {
    run_id: 1, task_id: 17, task_key: 'COURSE-1', task_title: 'Course sample', worker: 'Morgan',
    report: 'Initial feedback.', links: [],
  }
  fixture.state = [true]
  fixture.resources = {}
  fixture.pages = {
    '/reports/pending': (filters, options) => {
      assert.deepEqual(filters, { owner: 'Avery', project: 'COURSE' })
      assert.equal(options.limit, 10)
      assert.equal(options.firstPage.next_cursor, 8)
      return { data: { items: [first, { ...first, run_id: 2, report: 'Course details checked.' }], next_cursor: null } }
    },
  }
  const markup = renderToStaticMarkup(React.createElement(PendingReports, {
    owner: 'Avery', name: 'Avery', project: 'COURSE', initial: [first], total: 2, cursor: 8,
  }))
  assert.match(markup, /Course details checked\./)
  assert.match(markup, /href="#task-COURSE-1"/)
  assert.match(markup, /Initial feedback\./)
  assert.doesNotMatch(markup, /aria-label="Load more reports for Avery"/)
})

test('Activity and task history show only new sentences from a legacy receipt', () => {
  const headline = 'The reviewer checked all 12 sample exports across desktop and mobile layouts.'
  const details = 'Routed the findings to T-3, T-7, and T-12. The fixture covers rendered pages and expanded controls; native dialogs, external login, and transient errors were outside the sample.'
  const event = { ...selected, action: 'done', label: 'Completed', headline: undefined, note: headline + ' ' + details }
  for (const markup of [
    renderLog([event], { data: event }),
    renderToStaticMarkup(React.createElement(EventRow, { event })),
    renderToStaticMarkup(React.createElement(OutcomeRow, { events: [event] })),
  ]) {
    assert.equal(markup.split(headline).length - 1, 1)
    if (markup.includes('class="outcome-row"')) assert.doesNotMatch(markup, /<details/)
    else assert.match(markup, /<summary>Details<\/summary>/)
    assert.ok(markup.includes(details))
    assert.match(markup, /href="#event-18-log"/)
  }
})

test('Team Outcomes shows the authorized photo or initials alongside each actor name', () => {
  const photo = '/tasks/api/v1/avatars/fixture/digest'
  const actor = 'raft:agent:12345678-1234-1234-1234-123456789012'
  const latest = { ...selected, actor, actor_profile: { name: 'Portrait Agent', avatar_url: photo } }
  const older = { ...selected, id: 17, actor: 'No Photo', actor_profile: null }
  const render = events => renderToStaticMarkup(React.createElement(OutcomeRow, { events }))
  const portrait = /<img class="assignee-avatar"[^>]+alt=""\/><\/span>Portrait Agent<\/span>/
  const initials = /<span class="assignee-avatar initials" aria-hidden="true">NP<\/span><\/span>No Photo<\/span>/

  fixture.state = []
  const single = render([latest])
  assert.match(single, portrait)
  assert.ok(single.includes(photo))
  assert.ok(!single.includes(actor))

  const [compact, expanded] = render([latest, older]).split('<ol class="expanded-outcomes"')
  assert.match(compact, portrait)
  assert.match(expanded, portrait)
  assert.match(expanded, initials)
  assert.match(expanded, /href="#event-17-log"/)

  fixture.state = [photo]
  const failed = render([latest])
  assert.match(failed, /<span class="assignee-avatar initials" aria-hidden="true">PA<\/span><\/span>Portrait Agent<\/span>/)
  assert.ok(!failed.includes(photo))
})

test('Team Outcomes credits the peer result and preserves its acknowledgment in one row', () => {
  const result = {
    ...selected, id: 17, actor: 'Avery', action: 'transfer', headline: 'The sample checks passed.',
    note: 'The sample checks passed.', at: '2026-11-21T04:30:00Z',
    links: [{ label: 'Replay', url: 'https://example.com/replay' }],
  }
  const completed = {
    ...selected, actor: 'Morgan', action: 'done', headline: 'Applied the review.', note: 'Applied the review.',
    task_key: 'T-1', peer_request_outcome: {
      result, source_ticket: { key: 'T-30', title: 'Verify the export' },
    },
  }
  fixture.state = []
  const markup = renderToStaticMarkup(React.createElement(OutcomeRow, { events: [completed] }))
  assert.doesNotMatch(markup, /<details/)
  const [compact, details] = markup.split('<div class="outcome-details">')
  assert.equal(markup.split('class="outcome-row"').length, 2)
  assert.match(compact, /The sample checks passed\./)
  assert.match(compact, /Avery/)
  assert.match(compact, /href="#event-18-log"/)
  assert.match(compact, /Peer request for <a href="#task-T-30"/)
  assert.match(compact, /https:\/\/example\.com\/replay/)
  assert.doesNotMatch(compact, /Morgan|Applied the review/)
  assert.match(details, /Delivered result.*?href="#event-17-log"/s)
  assert.match(details, /Acknowledged.*?Morgan.*?href="#event-18-log".*?Applied the review/s)
})

test('typed provider and board work events use their distinct named marks in every Activity view', () => {
  const pull = [{ label: 'GitHub pull request', url: 'https://github.com/example/board/pull/17' }]
  const issue = [{ label: 'GitHub issue', url: 'https://github.com/example/board/issues/17' }]
  const github = (event_kind, links = pull, more = {}) => ({
    action: 'source-event', label: 'Source update', links,
    context: { source_kind: 'github', event_kind, ...more },
  })
  const cases = [
    [github('opened'), 'Pull request opened', 'git-pull-request'],
    [github('review-approved'), 'GitHub review', 'file-check'],
    [github('merged'), 'Pull request merged', 'git-merge'],
    [github('closed', pull, { pull_closed_without_merge: true }), 'Pull request closed without merge', 'git-pull-request-closed'],
    [github('closed'), 'Source update', 'arrow-up-right'],
    [github('opened', issue), 'Source update', 'arrow-up-right'],
    [{ action: 'start', label: 'Started' }, 'Started', 'play'],
    [{ action: 'decide', label: 'Decision recorded' }, 'Decision recorded', 'diamond'],
    [{ action: 'log', label: 'Decision', context: { decision: true } }, 'Decision', 'diamond'],
    [{ action: 'log', context: { work_kind: 'release-released' } }, 'Deployed', 'rocket'],
    [{ action: 'log', context: { work_kind: 'release-rolled_back' } }, 'Deployment rolled back', 'undo-2'],
    [{ action: 'log', context: { work_kind: 'local-merge' } }, 'Merged locally', 'git-merge'],
    [{ action: 'log', context: { stamp_review: { pull: 'example/board#17' } } }, 'Stamp review requested', 'file-check'],
    [{ action: 'transfer', context: { stamp_verdict: { verdict: 'approved' } } }, 'Stamp review', 'file-check'],
    [{ action: 'transfer', context: { manual_review_result: { pull: 'example/board#17' } } }, 'Manual pull request review', 'file-check'],
    [{ action: 'update', context: { peer_ask_ticket: 'T-3' } }, 'Peer request updated', 'messages-square'],
    [{ action: 'wait', label: 'Wait recorded', context: { peer_ask_ticket: 'T-3' } }, 'Wait recorded', 'clock'],
    [{ action: 'done', context: { peer_correction: { previous_close: 12 } } }, 'Peer result corrected', 'check'],
    [{ action: 'log', context: { audit: { action: 'checklist-complete' } } }, 'Checklist step completed', 'list-checks'],
    [{ action: 'log', context: { audit: { action: 'edit-task-details' } } }, 'Ticket details edited', 'pencil-line'],
    [{ action: 'log', context: { audit: { action: 'move-project' } } }, 'Ticket moved to another project', 'corner-up-right'],
    [{ action: 'log', label: 'Ticket reassigned', context: { ownership_action: 'reassign' } }, 'Ticket reassigned', 'corner-up-right'],
    [{ action: 'log', context: { extension: 'github-events', github_event: 'pull-merged' } }, 'Pull request merged', 'git-merge'],
    [{ action: 'log', context: { extension: 'github-events', github_event: 'deployed' } }, 'Deployed', 'rocket'],
    [{ action: 'done', label: 'Completed', context: { extension: 'github-events', github_event: 'deployed' } }, 'Completed', 'check'],
    [{ action: 'log', label: 'Checkpoint', context: { checkpoint: true } }, 'Checkpoint', 'bookmark'],
    [{ action: 'log', label: 'Activity logged', headline: 'Merged pull request #17.', links: pull }, 'Activity logged', 'message-square-text'],
    [{ action: 'update', label: 'Progress' }, 'Progress', 'pencil-line'],
    [{ action: 'done', label: 'Completed', headline: 'Fixed the CSV.' }, 'Completed', 'check'],
    [{ action: 'legacy', label: 'Legacy record' }, 'Legacy record', 'file-text'],
  ]
  for (const [fields, label, icon] of cases) {
    const event = { ...selected, ...fields }
    fixture.state = []
    const row = renderToStaticMarkup(React.createElement(EventRow, { event }))
    const ticket = renderToStaticMarkup(React.createElement(EventRow, { event, ticketActivity: true }))
    for (const markup of [row, ticket, renderLog([event], { data: event }), renderLog([event], { data: event }, 'event-18-log?detail=all')]) {
      assert.match(markup, new RegExp(
        `aria-label="${label}" title="${label}"><svg[^>]*class="lucide lucide-${icon}" aria-hidden="true" focusable="false"`,
      ), label)
    }
  }
})

test('Checkpoint Activity visibly labels the entry and keeps its rationale and evidence', () => {
  const event = {
    ...selected, label: 'Checkpoint', context: { checkpoint: true },
    details: 'We kept the native CSV parser because it preserves quoted fields.',
    links: [{ url: 'https://example.test/csv-cases', label: 'CSV fixture results' }],
  }
  const ticket = renderToStaticMarkup(React.createElement(EventRow, { event, ticketActivity: true }))
  const ordinary = renderLog([selected], { data: selected })
  for (const markup of [ticket, renderLog([event], { data: event }), renderLog([event], { data: event }, 'event-18-log?action=checkpoint')]) {
    assert.equal((markup.match(/<span>Checkpoint<\/span>/g) || []).length, 1)
    assert.match(markup, /The header was fixed\./)
    assert.match(markup, /because it preserves quoted fields\./)
    assert.match(markup, /href="https:\/\/example\.test\/csv-cases"/)
  }
  assert.doesNotMatch(ordinary, /<span>Checkpoint<\/span>|class="activity-mark checkpoint"/)
})

test('a single line or exactly repeated explicit details need no disclosure', () => {
  for (const event of [
    { ...selected, headline: undefined },
    { ...selected, details: selected.headline },
  ]) {
    assert.doesNotMatch(renderLog([event], { data: event }), /<summary>Details/)
    const row = renderToStaticMarkup(React.createElement(EventRow, { event }))
    assert.doesNotMatch(row, /<summary>Details/)
    assert.match(row, /href="#event-18-log"/)
  }
})

test('Only trimmed All summaries request presence and retain scoped outcome links', () => {
  for (const project of ['T', undefined]) {
    for (const present of [true, false]) {
      fixture.state = []
      fixture.pages = { '/reports': filters => {
        assert.deepEqual(filters, { view: 'all', summary: true, outcome_presence: true,
          ...(project ? { project } : { scope: 'all' }) })
        return { data: { items: [{ owner: 'Avery', has_recent_outcomes: present }] } }
      } }
      const html = renderToStaticMarkup(React.createElement(Reports, {
        team: true, project, projects: project ? undefined : [{ prefix: 'T' }], assigneeView: 'all',
      }))
      assert.equal(html.includes('All outcomes'), present)
      if (present) assert.ok(html.includes('section=outcomes-title&amp;' + (project ? 'project=T' : 'scope=all')))
      assert.doesNotMatch(html, /Recent outcomes/)
    }
  }
})

test('Summary uses the route’s assignee filter, including when the project has a configured roster', () => {
  function render(project, roster, assigneeView, expectedView) {
    fixture.state = [false]
    fixture.pages = { '/reports': filters => {
      assert.deepEqual(filters, { project, view: expectedView, summary: true })
      return { data: { items: [], next_cursor: null, ...(roster && { roster }) } }
    } }
    return renderToStaticMarkup(React.createElement(Reports, { project, assigneeView }))
  }

  for (const [project, roster, selection, expected] of [
    ['T', true, undefined, 'active'],
    ['T', true, 'all', 'all'],
    ['COURSE', false, 'all', 'all'],
  ]) {
    const page = render(project, roster, selection, expected)
    assert.match(page, /role="radiogroup"[^>]*aria-label="Assignees"/)
    for (const [view, label] of [['active', 'Active'], ['all', 'All']]) {
      assert.match(page, new RegExp(`role="radio" aria-checked="${view === expected}"[^>]*>${label}</button>`))
    }
    assert.doesNotMatch(page, /Other assignees|Recent \+ team/)
    assert.doesNotMatch(page, /Team overview/)
  }
})

test('Reports limits summary work and distinct outcomes without reducing totals', () => {
  const tasks = [1, 2].map(id => ({ id, key: 'T-' + id, title: 'Work ' + id, state: 'ready' }))
  const outcomes = [1, 1, 2].map((task, index) => ({
    id: index + 1, task_id: task, task_key: 'T-' + task, task_title: 'Result ' + task, at: selected.at, kind: 'done',
  }))
  fixture.state = []
  fixture.pages = { '/reports': filters => {
    assert.deepEqual(filters, { project: 'T', view: 'active', summary: true, preview_limit: 1 })
    return { data: { items: [{ owner: 'Avery', tasks, task_count: 12, recent_outcomes: outcomes }] } }
  } }
  const html = renderToStaticMarkup(React.createElement(Reports, { project: 'T', previewLimit: 1 }))
  assert.match(html, /Work 1.*Result 1.*\+11 more tasks/)
  assert.doesNotMatch(html, /Work 2|Result 2/)
})

test('All projects shows combined owner status links and retains project labels on task rows', () => {
  const projects = [
    { prefix: 'T', title: 'Taskboard' },
    { prefix: 'DEMO', title: 'Demo project' },
    { prefix: 'EMPTY', title: 'Empty project' },
  ]
  const report = (project, task, run) => ({
    owner: 'Avery', tasks: [{ id: task, key: `${project}-1`, title: 'Check the sample', state: 'ready', note: 'Read the sample.' }],
    task_count: 1, task_counts: { ready: 1 },
    pending_reports: [{ run_id: run, task_id: task, task_key: `${project}-1`, task_title: 'Check the sample', worker: 'Blake' }],
    pending_reports_before: run, report_count: 2,
  })
  const pendingScopes = []
  const requestScopes = []
  fixture.state = []
  const primary = report('T', 1, 8)
  const secondary = report('DEMO', 2, 9)
  fixture.pages = {
    '/reports': filters => {
      assert.deepEqual(filters, { view: 'active', scope: 'all', summary: true })
      return { data: { items: [{ ...primary, projects: ['T', 'DEMO'],
        tasks: [...primary.tasks, ...secondary.tasks], task_count: 2, task_counts: { ready: 2, human_review: 0 },
        project_unfinished_counts: { T: 3, DEMO: 4 },
        pending_reports: [...secondary.pending_reports, ...primary.pending_reports], report_count: 3,
      }] } }
    },
    '/reports/pending': (filters, options) => {
      pendingScopes.push([filters.owner, filters.scope, filters.view, options.firstPage.next_cursor])
      return { data: options.firstPage, loadMore() {} }
    },
    '/reports/request-log': filters => {
      requestScopes.push(filters)
      return { data: { items: [{
        id: 'peer:1', phase: 'asked', source_key: 'DEMO-1', request_key: 'DEMO-2', request_title: 'Review the sample',
      }] } }
    },
  }
  const markup = renderToStaticMarkup(React.createElement(Reports, { project: 'DEMO', projects }))
  assert.deepEqual(pendingScopes, [])
  assert.deepEqual(requestScopes, [{ scope: 'all' }])
  assert.equal((markup.match(/class="report-owner"/g) || []).length, 1)
  assert.equal((markup.match(/id="request-log-title"/g) || []).length, 1)
  assert.equal((markup.match(/<h1 id="reports">Reports<\/h1>/g) || []).length, 1)
  assert.match(markup, /class="report-project-label">Taskboard<\/span>/)
  assert.match(markup, /class="report-project-label">Demo project<\/span>/)
  assert.match(markup, /href="#dri=Avery&amp;section=ready-title&amp;scope=all">Ready <strong>2<\/strong>/)
  assert.doesNotMatch(markup, /unfinished=true|human_review-title/)
  assert.match(markup, /href="#task-DEMO-1"/)
  assert.match(markup, /href="#task-DEMO-2"[^>]*>Review the sample/)
  assert.doesNotMatch(markup, /Empty project|Worker reports to review|Load more reports for Avery/)
})

test('Team scopes Peer Asks to the selected projects and skips Watching and denied reads', () => {
  const scopes = []
  const viewer = { id: 'sam', name: 'Sam', kind: 'human' }
  const render = props => renderToStaticMarkup(React.createElement(Reports, {
    team: true, project: 'T', viewer, sharedRequests: { data: { items: [] } }, ...props,
  }))
  fixture.state = []
  fixture.pages = {
    '/reports': { data: { items: [] } },
    '/reports/request-log': filters => {
      scopes.push(filters)
      return { data: { items: filters.project ? [] : [
        { id: 'peer:1', phase: 'asked', source_key: 'T-1', request_key: 'T-2', request_title: 'Review the sample' },
      ] } }
    },
  }
  assert.doesNotMatch(render({}), /Peer Asks/)
  const all = render({ projects: [{ prefix: 'T', title: 'Taskboard' }] })
  assert.match(all, /Peer Asks.*href="#task-T-2".*Review the sample.*Taskboard/)
  assert.doesNotMatch(render({ assigneeView: 'watching' }), /Peer Asks/)
  fixture.pages['/reports'] = { error: { status: 403, message: 'Denied' } }
  assert.doesNotMatch(render({}), /Peer Asks/)
  assert.deepEqual(scopes, [{ project: 'T' }, { scope: 'all' }])
})

test('Reports retains its route filter while loading or showing an error', () => {
  function render(project, assigneeView, result) {
    fixture.state = [false]
    fixture.pages = { '/reports': filters => {
      assert.deepEqual(filters, { project, view: assigneeView, summary: true })
      return result
    } }
    return renderToStaticMarkup(React.createElement(Reports, { project, assigneeView }))
  }

  const failure = { error: new Error('Try later.'), retry() {} }
  const initialError = render('T', 'active', failure)
  assert.match(initialError, /Unable to load reports.*Retry/)
  assert.match(initialError, /role="radio" aria-checked="true"[^>]*>Active<\/button>/)
  assert.match(render('COURSE', 'all', { pending: true }), /role="radio" aria-checked="true"[^>]*>All<\/button>/)
})

test('Reports shows linked and unlinked asks in one request log without recipient-only notices', () => {
  const calls = []
  function feed(path, items) {
    return filters => {
      assert.deepEqual(filters, { project: 'COURSE' })
      calls.push(path)
      return { data: { items, next_cursor: 4 }, loadMore() {} }
    }
  }
  fixture.pages = {
    '/reports/request-log': feed('request log', [{
      id: 'review:1', source_id: 5, source_key: 'COURSE-2', source_title: 'Review samples',
      recipient: 'Morgan', next_owner: 'Morgan', review: true, phase: 'start_unconfirmed',
    }, {
      id: 'peer:2', source_id: 6, source_key: 'COURSE-3', source_title: 'Review the changes',
      request_title: 'Verify the export on a phone',
      request_key: 'COURSE-4', requester: 'Morgan', recipient: 'Avery', next_owner: 'Morgan', phase: 'acknowledgment',
      requester_profile: { name: 'Morgan', avatar_url: '/avatar/morgan' },
      recipient_profile: { name: 'Avery', avatar_url: '/avatar/avery' },
      next_owner_profile: { name: 'Morgan', avatar_url: '/avatar/next-owner' },
      response: { id: 11 },
    }, {
      id: 'peer:3', source_id: 8, source_key: 'COURSE-5', source_title: 'Check the sample',
      request_key: 'COURSE-6', requester: 'Morgan', recipient: 'Avery', phase: 'done',
      resolution: { id: 12 },
    }, {
      id: 'peer:4', source_id: 9, request_key: 'COURSE-7', recipient: 'Avery', phase: 'asked',
    }]),
    '/notifications/decisions': feed('decisions', [{
      id: 4, key: 'COURSE-1', title: 'Choose sample', note: 'Recipient-only decision.',
    }]),
    '/notifications/requests': feed('requests', [{
      id: 2, task_id: 5, task_key: 'COURSE-2', task_title: 'Review samples', reason: 'Recipient-only attention.',
    }]),
  }

  const render = viewer => {
    return renderToStaticMarkup(React.createElement(QueuedAsks, { project: 'COURSE', viewer }))
  }
  const reader = render(null)
  assert.deepEqual(calls, ['request log'])
  assert.equal((reader.match(/aria-label="Requests"/g) || []).length, 1)
  assert.match(reader, /data-report-row="review:1"[^]*?href="#task-COURSE-2"/)
  assert.match(reader, /class="visually-hidden">Next for Morgan<\/span>/)
  assert.match(reader, /Start unconfirmed/)
  assert.match(reader, /href="#task-COURSE-4"[^>]*>Verify the export on a phone<\/a>/)
  assert.match(reader, /Ready to acknowledge/)
  assert.match(reader, /request-participant-pair[^>]*>.*src="\/avatar\/morgan".*src="\/avatar\/avery"/)
  assert.doesNotMatch(reader, /request-summary-avatar|\/avatar\/next-owner/)
  assert.match(reader, /request-terminal[\s\S]*href="#task-COURSE-6"/)
  assert.doesNotMatch(reader, /request-details|<summary|href="#event-(11|12)-log"/)
  assert.match(reader, /aria-label="Load more requests"/)
  assert.doesNotMatch(reader, /Recipient-only/)
  const signedIn = render({ id: 'Avery' })
  assert.deepEqual(calls, ['request log', 'request log'])
  assert.doesNotMatch(signedIn, /Recipient-only/)
  assert.match(signedIn, /href="#task-COURSE-4"/)
  assert.doesNotMatch(reader, /class="request-action"/)
  assert.doesNotMatch(signedIn, /class="request-action"/)
  const requester = render({ id: 'Morgan' })
  assert.equal((requester.match(/class="request-action"/g) || []).length, 1)
  assert.match(requester, /class="request-action" href="#event-11-log">Review response<\/a>/)
  assert.doesNotMatch(requester, /Peer Asks display|Verbose|<details/)
  assert.equal((requester.match(/href="#task-COURSE-4"/g) || []).length, 1)
  assert.match(requester, /href="#task-COURSE-7"[^>]*><span class="ticket-id">COURSE-7<\/span><\/a>/)
})

test('compact requests keep participants in place when the same ask receives a response', () => {
  const requester = 'raft:agent:12345678-1234-1234-1234-123456789abc'
  const ask = { id: 'peer:1', source_key: 'T-1', request_key: 'T-2', request_title: 'Check the exported totals',
    requester, requester_profile: { name: 'Avery' }, recipient: 'Blake', phase: 'asked' }
  const render = item => {
    fixture.pages = { '/reports/request-log': { data: { items: [item] } } }
    return renderToStaticMarkup(React.createElement(QueuedAsks, { project: 'T' }))
  }

  const asked = render(ask)
  assert.match(asked, /Request from Avery to Blake/)
  assert.match(asked, /request-participant-pair[^>]*>[\s\S]*Avery<\/span>[\s\S]*lucide-arrow-right[\s\S]*Blake<\/span>/)
  assert.doesNotMatch(asked, /lucide-arrow-left|123456789abc/)

  const responded = render({ ...ask, phase: 'acknowledgment', response: { id: 42 } })
  assert.match(responded, /Response from Blake to Avery/)
  assert.match(responded, /request-participant-pair[^>]*>[\s\S]*Avery<\/span>[\s\S]*lucide-arrow-left[\s\S]*Blake<\/span>/)
  assert.doesNotMatch(responded, /lucide-arrow-right|123456789abc/)

  const legacy = render({ ...ask, phase: 'done', requester_profile: null, recipient: null, resolution: { id: 43 } })
  assert.match(legacy, /Request from Raft agent to Responder unavailable/)
  assert.match(legacy, /lucide-arrow-right/)
  assert.doesNotMatch(legacy, /lucide-arrow-left|123456789abc/)
})

test('compact requests show one participant only for matching signed identities', () => {
  const requester = 'raft:agent:12345678-1234-1234-1234-123456789abc'
  const other = 'raft:agent:12345678-1234-1234-1234-123456789abd'
  const profile = { name: 'Avery', avatar_url: '/avatar/avery' }
  const ask = {
    id: 'peer:1', source_key: 'T-1', request_key: 'T-2', request_title: 'Check the exported totals',
    requester, recipient: requester, requester_profile: profile, recipient_profile: profile,
    next_owner: requester, next_owner_profile: profile, phase: 'asked',
  }
  const render = item => {
    fixture.pages = { '/reports/request-log': { data: { items: [item] } } }
    return renderToStaticMarkup(React.createElement(QueuedAsks, { project: 'T', viewer: { id: requester } }))
  }

  const opened = render(ask)
  assert.match(opened, /Self-request by Avery/)
  assert.equal((opened.match(/class="inline-profile request-person"/g) || []).length, 1)
  assert.doesNotMatch(opened, /lucide-arrow-(left|right)|Next for Avery/)

  const returned = render({ ...ask, phase: 'acknowledgment', response: { id: 42 } })
  assert.match(returned, /Response to self-request by Avery/)
  assert.equal((returned.match(/class="inline-profile request-person"/g) || []).length, 1)
  assert.match(returned, /href="#event-42-log">Review response<\/a>/)

  const namesakes = render({ ...ask, recipient: other, next_owner: other })
  assert.match(namesakes, /Request from Avery to Avery/)
  assert.equal((namesakes.match(/class="inline-profile request-person"/g) || []).length, 2)
  assert.match(namesakes, /lucide-arrow-right/)
})

test('a legacy hold, decision context, and evidence remain accessible', () => {
  const note = 'Checks passed. Do not deploy ' + 'a'.repeat(64) + ' until approval.'
  const hold = { ...selected, note, headline: undefined,
    links: [{ label: 'Hold evidence', url: 'https://example.test/hold' }] }
  const holdMarkup = renderLog([hold], { data: hold })
  assert.match(holdMarkup, /Hold recorded/)
  assert.ok(holdMarkup.includes(note))
  assert.equal(holdMarkup.split('Hold evidence').length - 1, 1)

  const decision = { ...selected, action: 'decide',
    context: { choice: 'CSV', decision_reason: '- Keep the existing import.\n- Check the sample.' } }
  const decisionMarkup = renderLog([decision], { data: decision })
  assert.match(decisionMarkup, /<summary>Details<\/summary>/)
  assert.match(decisionMarkup, /<strong>Reason<\/strong><\/p>.*<ul><li>Keep the existing import\.<\/li><li>Check the sample\.<\/li><\/ul>/)
})

test('ticket detail uses the current record and keeps sources and evidence', () => {
  fixture.resources = { '/tasks/1': { data: {
    task: { id: 1, key: 'T-1', title: 'Check the CSV', state: 'in_progress', summary_label: 'Current step',
      note: 'Verify the updated header.', dri: 'Morgan', links: [{ label: 'Sample', url: 'https://example.test/sample' }] },
    brief: 'Compare the sample rows.', checklist: [], workers: [],
    sources: [{ label: 'Runbook', url: 'https://example.test/runbook' }],
    tasknote: { label: 'Edited TaskNote', url: '/old-note' },
  } } }
  fixture.pages = { '/tasks/1/activity': { data: { items: [selected] } } }
  fixture.state = []
  const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session: {} }))
  assert.match(markup, /Verify the updated header\./)
  assert.match(markup, /Compare the sample rows\./)
  assert.match(markup, /The header was fixed\./)
  assert.match(markup, /href="https:\/\/example\.test\/sample">Sample<\/a>/)
  assert.match(markup, /href="https:\/\/example\.test\/runbook">Runbook<\/a>/)
  assert.doesNotMatch(markup, /Edited TaskNote|\/old-note|Current status below/)
  assert.doesNotMatch(markup, /class="detail-checklist"/)
})

test('the portal can open a public ticket graph without relationship edits', () => {
  const task = { id: 7, key: 'T-7', title: 'Hosting instructions', state: 'ready' }
  const dependency = { id: 8, key: 'T-8', title: 'Network setup', url: '/tickets/T-8', record_kind: 'ticket' }
  fixture.resources = {
    '/tasks/T-7': { data: { task, checklist: [], sources: [], workers: [], can_add_relationships: true } },
    '/tasks/T-7/dependency-edges': { data: { items: [{ source: task, target: dependency }] } },
  }
  fixture.pages = {
    '/knowledge': { data: { items: [{ id: 9, key: 'T-9', title: 'Published guidance' }] } },
  }
  fixture.state = []
  const session = { data: { actor: { kind: 'portal' } } }
  const render = detailContext => renderToStaticMarkup(React.createElement(TaskDetail, {
    id: task.key, session, detailContext,
  }))
  try {
    const detail = render('')
    assert.match(detail, /graph=true[^>]*>.*Open graph/)
    assert.match(detail, /Blocked by.*Network setup/)
    assert.match(detail, /Supported by.*Published guidance/)
    assert.doesNotMatch(detail, /Edit ticket|Add relationship/)

    const graph = render('graph=true')
    assert.match(graph, /Back to detail/)
    assert.match(graph, /Blocked by.*Network setup/)
    assert.match(graph, /Supported by.*Published guidance/)
    assert.doesNotMatch(graph, /Add relationship/)
  } finally {
    fixture.resources = {}
    fixture.pages = {}
  }
})

test('ticket title links only to available event sources, keeping all links in Sources', () => {
  const task = { id: 7, key: 'T-7', title: 'Review the import', state: 'ready' }
  const first = { url: '#event-15-log', label: 'Original request', event_source: true }
  const second = { url: 'https://github.com/example/board/issues/8', label: 'Follow-up', event_source: true }
  const other = [{ ...first, event_source: false }, { ...first, unavailable: true, url: null },
    { ...second, url: 'javascript:void(0)' }]
  function render(sources) {
    fixture.state = []
    fixture.pages = {}
    fixture.resources = { '/tasks/T-7': { data: { task, checklist: [], sources, workers: [] } } }
    return renderToStaticMarkup(React.createElement(TaskDetail, { id: 'T-7', session: {} }))
  }
  try {
    assert.doesNotMatch(render(other), /ticket-event-source/)
    assert.doesNotMatch(render([first]), /\+1/)
    const html = render([...other, first, second])
    assert.match(html, /<\/h1><p class="ticket-event-source"><span>Source event ·<\/span><a href="#event-15-log">Original request · Activity #15<\/a><span>\+1<\/span><\/p>/)
    assert.match(html, /Sources · 5/)
    assert.match(html, /href="https:\/\/github.com\/example\/board\/issues\/8"/)
  } finally {
    fixture.resources = {}
  }
})

test('ticket detail keeps Goal health separate from workflow status and links the completed Review', () => {
  const at = '2026-11-23T17:00:00Z'
  const task = { id: 7, key: 'T-7', title: 'Track the fixture', state: 'parked', summary_label: 'Review' }
  function render(goalHealth, goal) {
    fixture.state = []
    fixture.pages = {}
    fixture.resources = { '/tasks/T-7': { data: {
      task, checklist: [], sources: [], workers: [], goal_health: goalHealth, goal,
    } } }
    return renderToStaticMarkup(React.createElement(TaskDetail, { id: 'T-7', session: {} }))
  }
  const reviewed = render({
    health_status: 'overdue',
    assessment: { status: 'on_track', at: '2026-11-22T17:00:00Z', event_id: 20 },
    latest_review: { at, event_id: 28 },
  })
  assert.match(reviewed, /Parked.*Goal health.*data-status="overdue">Overdue/)
  assert.match(reviewed, /href="#event-28-log">Reviewed <time dateTime="2026-11-23T17:00:00Z"/)
  assert.doesNotMatch(reviewed, /On track|#event-20-log/)
  assert.match(render({ health_status: 'unassessed', latest_review: { at } }),
    /Not assessed.*<span>Reviewed <time dateTime="2026-11-23T17:00:00Z"/)
  assert.match(render({ health_status: 'at_risk', assessment: { at, event_id: 28 } }),
    /At risk.*href="#event-28-log"/)
  assert.doesNotMatch(render(null), /Goal health|report-goal-health/)

  const pending = render({ health_status: 'pending_done' }, { deadline: '2020-11-28', tickets: [] })
  assert.match(pending, /Parked.*Goal health.*data-status="pending_done">Pending Done/)
  assert.match(pending, /The Goal owner still needs to review the outcome\./)
  assert.match(pending, /Due.*<time dateTime="2020-11-28">2020-11-28<\/time>/)
  assert.doesNotMatch(pending, /Overdue|No review assessment/)
})

test('the named decision recipient can answer from ticket reading mode', () => {
  const task = {
    id: 7, key: 'COURSE-7', title: 'Choose an export format', state: 'human_review',
    summary_label: 'Decision', waiting_on: 'sam', waiting_profile: { name: 'Sam Example' },
    event_id: 41, note: 'Which format should we use?', context: { choices: ['CSV', 'JSON'] },
  }
  fixture.pages = {}
  const render = (actor, requestId) => {
    fixture.resources = { '/tasks/COURSE-7': { data: {
      task: { ...task, decision_request_id: requestId }, checklist: [], sources: [], workers: [],
    } } }
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskDetail, {
      id: 'COURSE-7', session: { data: { actor } },
    }))
  }
  const sam = { kind: 'human', id: 'sam' }
  const assigned = render(sam, 41)
  assert.match(assigned, /Sam Example/)
  assert.match(assigned, /<section[^>]+aria-label="Question"[^>]*>.*<h2>Question<\/h2>.*Which format/)
  assert.doesNotMatch(assigned, /aria-label="Ask"/)
  assert.doesNotMatch(assigned, /aria-label="Edit ticket"/)
  assert.match(assigned, /<form class="ownership-form decision-form"/)
  assert.match(assigned, /href="#inbox\?type=question"[^>]*><span class="navigation-label"><span[^>]*>Return to Inbox<\/span><span>Return to Inbox<\/span>/)
  assert.match(assigned, /name="decision-choice" value="CSV"/)
  assert.match(assigned, /aria-describedby="decision-answer-format-41".*Supports multiline text and Markdown\./)
  assert.match(assigned, /aria-describedby="decision-details-format-41".*Block Markdown, including fenced Mermaid diagrams\./)
  assert.match(assigned, /role="group" aria-label="Inbox actions".*>Reply</)
  assert.doesNotMatch(assigned, /Select Edit to answer/)
  for (const readOnly of [render(sam, null), render({ kind: 'human', id: 'other' }, null),
    render({ kind: 'agent', id: 'sam' }, null)]) {
    assert.match(readOnly, /CSV/)
    assert.doesNotMatch(readOnly, /class="ownership-form decision-form"|>Reply<|Return to Inbox/)
  }
})

test('ticket details show the saved schedule and populated properties without repeating them in the work note', () => {
  const record = {
    task: { id: 1, key: 'T-1', title: 'Check the CSV', state: 'parked', summary_label: 'Reason for parking',
      note: 'Wait for a fresh input file.', context: {}, tags: ['fixture'], eta: '2030-04-04T20:00:00Z' },
    brief: 'Compare the sample rows.', checklist: [], sources: [], workers: [],
  }
  const zone = createTimeZoneFormatters('America/New_York')
  fixture.resources = { '/tasks/1': { data: record } }
  fixture.pages = {}
  const render = (context, wide = false) => {
    record.task.context = context
    fixture.state = [true, false, wide]
    return renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: zone },
      React.createElement(TaskDetail, { id: 1, session: {} })))
  }
  for (const wide of [false, true]) {
    const date = render({ review_after: '2030-04-01' }, wide)
    assert.match(date, /class="ticket-properties"><div><dt>Review date<\/dt><dd><time dateTime="2030-04-01">2030-04-01<\/time>/)
    assert.match(date, /<dt>Estimated completion<\/dt><dd><time/)
    assert.match(date, /<dt>Tags<\/dt><dd>fixture<\/dd>/)
    assert.equal(date.split('2030-04-01').length, 3)
    assert.match(date, /Wait for a fresh input file\./)
    assert.match(date, /Compare the sample rows\./)
    assert.doesNotMatch(date, /Review on or after|<dt>Defer until/)
    const instant = '2030-04-02T03:30:00Z'
    const exact = render({ defer_until: instant }, wide)
    assert.ok(exact.includes(`<dt>Defer until</dt><dd><time dateTime="${instant}">${zone.formatTimestamp(instant)}</time>`))
    assert.doesNotMatch(exact, /<dt>Review date|Deferred until/)
  }
  delete record.task.eta
  delete record.task.tags
  assert.doesNotMatch(render({}), /ticket-properties|<dt>Review date|<dt>Defer until/)
})

test('wait cycle escalation appears in project agent prompts and can be edited by managers', () => {
  const path = '/projects/COURSE/field-guidance'
  const key = 'wait-cycle-escalation'
  const prompt = 'Ask the project owner which ticket should move next.'
  const previous = fixture.resources
  const render = (editable, prompts_editable) => {
    fixture.resources = { [path]: { data: { editable, prompts_editable, prompts: {
      checkpoint: { source: 'default', prompt: 'Record the result.', example: { note: 'The fixture passed.' } },
      wait: { source: 'default', prompt: 'Verify the specific dependency.' },
      [key]: { source: 'default', prompt },
    } } } }
    return renderToStaticMarkup(React.createElement(AgentPromptSettings, {
      project: 'COURSE', initialPrompt: key,
    }))
  }
  try {
    const manager = render(true)
    assert.match(manager, /id="agent-prompt-checkpoint".*<h3[^>]*>Checkpoint<\/h3>/)
    assert.match(manager, /id="agent-prompt-wait".*<h3[^>]*>Wait<\/h3>/)
    assert.match(manager, /aria-label="Edit wait prompt"/)
    assert.match(manager, /id="agent-prompt-wait-cycle-escalation".*<h3[^>]*>Wait cycle escalation<\/h3>/)
    assert.ok(manager.includes(prompt))
    assert.match(manager, /aria-label="Edit wait cycle escalation prompt"/)
    assert.doesNotMatch(manager, /<textarea|Save prompt/)
    assert.doesNotMatch(manager, /Applies to/)
    assert.match(render(false, true), /aria-label="Edit wait cycle escalation prompt"/)
    const member = render(false, false)
    assert.ok(member.includes(prompt))
    assert.doesNotMatch(member, /aria-label="Edit|<textarea|Save prompt/)
  } finally {
    fixture.resources = previous
  }
})

test('ticket reading shows the saved brief without mounting editor guidance', () => {
  fixture.resources = {
    '/tasks/7': { data: {
      task: { id: 7, key: 'COURSE-7', title: 'Review the sample', state: 'in_progress', summary_label: 'Current step' },
      brief: 'Original instructions.', checklist: [], sources: [], workers: [], can_edit_details: true,
    } },
  }
  fixture.pages = {}
  fixture.resourceReads = []
  try {
    for (const kind of ['agent', 'human', 'portal']) {
      fixture.state = []
      const session = { data: { actor: { kind, id: 'Avery' } } }
      const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: 7, session }))
      assert.match(markup, /Original instructions\./)
      assert.doesNotMatch(markup, /Edit ticket|Save details|Post update|field-guidance-help/)
    }
    assert.ok(!fixture.resourceReads.some(path => path?.endsWith('/field-guidance')))
  } finally {
    delete fixture.resourceReads
  }
})

test('Still working until belongs to the active owner step and shows early resume', () => {
  const task = { id: 1, key: 'T-1', title: 'Read sample', state: 'in_progress', dri: 'Avery', event_id: 23 }
  const record = { task, checklist: [], sources: [], workers: [] }
  fixture.resources = { '/tasks/1': { data: record } }
  fixture.pages = {}
  function render(kind = 'agent') {
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session: { data: { actor: { kind, id: 'Avery' } } } }))
  }
  assert.doesNotMatch(render(), /Still working until/)
  record.stalled_pause = null
  assert.match(render(), /Still working until.*Park the ticket between runs.*Reason.*required.*Pause reminders/s)
  record.stalled_pause = { until: '2030-04-01T19:05:00Z', reason: 'Reviewing results' }
  assert.match(render(), /Still working until.*19:05:00Z.*Reviewing results.*Resume reminders now/s)
  for (const kind of ['portal', 'human']) assert.doesNotMatch(render(kind), /Reviewing results/)
  task.dri = 'Sam'
  assert.doesNotMatch(render(), /Reviewing results/)
  task.dri = 'Avery'
  task.state = 'ready'
  assert.doesNotMatch(render(), /Still working until/)
})

test('ticket readers see checklists and fields even when the API marks them editable', () => {
  const record = {
    task: { id: 1, key: 'T-1', title: 'Check the CSV', state: 'in_progress', dri: 'Morgan',
      checklist_completed: 1, checklist_total: 1, tags: ['sample'] },
    checklist: [{ position: 1, label: 'Read the input', checked: 1 }],
    sources: [], workers: [], can_edit_details: true, can_edit_checklist: true, can_edit_checklist_text: true,
    tag_editable: true, ticket_fields: { editable: true, fields: [{ key: 'hours', label: 'Agent hours', value: 75 }] },
  }
  fixture.resources = { '/tasks/1': { data: record } }
  fixture.pages = {}
  for (const kind of ['agent', 'human', 'portal']) {
    fixture.state = []
    const session = { data: { actor: { kind, id: 'Morgan' } } }
    const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session }))
    assert.match(markup, /Read the input/)
    assert.match(markup, /<dt>Agent hours<\/dt>/)
    assert.match(markup, /<dt>Tags<\/dt><dd>sample<\/dd>/)
    assert.doesNotMatch(markup, /Save details|Edit step 1|Add checklist step|Reopen step|Remove step|Remove tag|<textarea/)
  }
})

test('ticket detail opens its checklist with a progress count and readable step states', () => {
  const started = '2026-11-21T01:00:00Z'
  const completed = '2026-11-21T02:00:00Z'
  fixture.resources = { '/tasks/1': { data: {
    task: { id: 1, key: 'T-1', title: 'Check the CSV', state: 'in_progress', dri: 'Morgan',
      checklist_completed: 1, checklist_total: 3 },
    checklist: [
      { position: 1, label: 'Read the input', checked: 1, started_at: started, completed_at: completed,
        started_by: 'Avery', started_by_name: 'Avery Reader', completed_by: 'Blake', completed_by_name: 'Blake Writer' },
      { position: 2, label: 'Check the sums', started_at: started },
      { position: 3, label: 'Write the result' },
    ],
    sources: [], workers: [],
  } } }
  fixture.pages = {}
  fixture.state = []
  const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session: {} }))
  assert.match(markup, /<details class="detail-checklist" open=""><summary><span>Checklist<\/span><span>1 of 3 complete<\/span><\/summary>/)
  assert.match(markup, /aria-label="Complete"><svg[^>]*>.*?<\/svg><\/span><span class="checklist-step-number">1<\/span>.*?Read the input/)
  assert.match(markup, /aria-label="In progress"><svg[^>]*>.*?<\/svg><\/span><span class="checklist-step-number">2<\/span>.*?Check the sums/)
  assert.match(markup, /aria-label="Pending"><svg[^>]*>.*?<\/svg><\/span><span class="checklist-step-number">3<\/span>.*?Write the result/)
  assert.match(markup, /by Avery Reader/)
  assert.match(markup, /by Blake Writer/)
})

test('ticket detail offers Show more only above 30 visible relationships', () => {
  for (const count of [0, 30, 31, 45]) {
    fixture.resources = { '/tasks/1': { data: {
      task: { id: 1, key: 'T-1', title: 'Example', state: 'in_progress', dri: 'Morgan' },
      sources: [], workers: [], checklist: [],
      peer_relationships: count ? [{ kind: 'peer_request', direction: 'incoming',
        target: { id: 2, key: 'T-2', title: 'Example 0', url: '#task-T-2' } }] : [],
      related_tasks: Array.from({ length: count }, (_, i) => ({
        id: i + 2, key: `T-${i + 2}`, title: `Example ${i}`, url: `#task-T-${i + 2}`,
      })),
    } } }
    fixture.pages = {}
    fixture.state = []
    if (count) fixture.resources['/tasks/T-1/dependency-edges'] = { data: { items: [
      { source: { key: 'T-1' }, target: { key: 'T-2', url: '#task-T-2', title: 'Example 0',
        step: { position: 3, label: 'Verify preview' } } },
    ] } }
    const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session: { data: { actor: { kind: 'portal' } } } }))
    if (count) assert.match(markup, /Blocked by.*Peer requests.*Example 0.*Step 3. Verify preview/)
    assert.equal((markup.match(/class="record-relationship-link"/g) || []).length, Math.min(count, 30))
    assert.equal(markup.includes('>Show more</button>'), count > 30)
  }
})

test('each ticket worker disclosure contains its assignment and result', () => {
  fixture.resources = { '/tasks/1': { data: {
    task: { id: 1, key: 'T-1', title: 'Check the CSV', state: 'in_progress', dri: 'Morgan' },
    checklist: [], sources: [], workers: [
      { id: 1, worker: 'River', status: 'planned', role: 'review', effort: 'high', brief: 'Verify **the rows**.' },
      { id: 2, worker: 'Sky', status: 'collected', role: 'build', brief: 'Legacy assignment.',
        report: 'Verified the output.', result: 'completed' },
    ],
  } } }
  fixture.pages = { '/tasks/1/activity': { data: { items: [] } } }
  fixture.state = []
  const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session: {} }))
  const runs = [...markup.matchAll(/<details class="worker-run-details">(<summary>.*?)<\/details>/g)].map(match => match[1])
  assert.equal(runs.length, 2)
  assert.match(runs[0], /W-1 · River.*?<\/summary>.*?<h3>Assignment<\/h3>.*?<strong>Assigned effort<\/strong> · high/)
  assert.match(runs[0], /<h3>Result<\/h3><p class="section-message">No result recorded\.<\/p>/)
  assert.match(runs[1], /W-2 · Sky.*?<\/summary>.*?<h3>Result<\/h3>.*?Verified the output\./)
  assert.match(markup, /Verify <strong>the rows<\/strong>/)
  assert.match(markup, /Legacy assignment\./)
  assert.equal(markup.split('Assigned effort').length, 2)
})

test('compact ticket history keeps only additional legacy prose in Activity details', () => {
  const render = fields => renderToStaticMarkup(React.createElement(EventRow, {
    ticketActivity: true, event: { ...selected, headline: undefined, links: [], ...fields },
  }))
  const wait = render({ action: 'wait', waiting_on: 'Fixture reviewer', note: 'Send the revised CSV.' })
  assert.match(wait, /Wait note Fixture reviewer · Send the revised CSV\./)
  assert.equal(wait.split('Send the revised CSV.').length, 2)
  assert.doesNotMatch(wait, /<summary>Activity details/)
  const legacy = render({ task_title: 'Review export', action: 'done',
    note: 'Review export. I completed the work. The header now matches. Three rows were checked.' })
  assert.equal(legacy.split('The header now matches.').length, 2)
  assert.match(legacy, /<summary>Activity details<\/summary>/)
  assert.match(legacy, /Three rows were checked\./)
  const choice = render({ action: 'decide', note: 'CSV.', context: { choice: 'CSV' } })
  assert.doesNotMatch(choice, /CSV · CSV|<summary>Activity details/)
  const hold = render({ action: 'log', note: 'Two cases passed. Hold the upload. The third is missing.' })
  assert.equal(hold.split('Hold the upload.').length, 2)
  assert.match(hold, /Two cases passed\. The third is missing\./)
})

test('ticket activity shows photos or initials and a relative link with an exact timestamp', t => {
  t.mock.method(Date, 'now', () => Date.parse('2026-11-21T08:00:01Z'))
  const photo = '/tasks/api/v1/avatars/fixture/digest'
  fixture.resources = { '/tasks/1': { data: {
    task: { id: 1, key: 'T-1', title: 'Check the CSV', state: 'waiting', summary_label: 'Result',
      dri: 'Portrait Agent', dri_profile: { avatar_url: photo } },
    checklist: [], workers: [], sources: [],
  } } }
  const at = '2026-11-21T07:59:00Z'
  fixture.pages = { '/tasks/1/activity': { data: { items: [
    { ...selected, actor: 'Portrait Agent', actor_profile: { avatar_url: photo }, at },
    { ...selected, id: 19, actor: 'Missing Photo', at },
  ] } } }
  const zone = createTimeZoneFormatters('America/Los_Angeles')
  for (const session of [{}, { data: { actor: { kind: 'agent', id: 'Signed-in agent' } } }]) {
    fixture.state = []
    const markup = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, { value: zone },
      React.createElement(TaskDetail, { id: 1, session })))
    assert.ok(markup.includes(`<span class="inline-profile ticket-event-actor"><span class="inline-media inline-avatar"><img class="assignee-avatar" src="${photo}" width="20" height="20" alt=""/></span>Portrait Agent`))
    assert.match(markup, /class="inline-profile ticket-event-actor"><span class="inline-media inline-avatar"><span class="assignee-avatar initials" aria-hidden="true">MP<\/span><\/span>Missing Photo/)
    assert.match(markup, /class="detail-owner"><span class="assignee"><span class="assignee-label">Owner <span class="inline-profile"><span class="inline-media inline-avatar"><img class="assignee-avatar"[^>]+\/><\/span><a[^>]+>Portrait Agent<\/a><\/span>/)
    assert.match(markup, /class="detail-meta ticket-status-meta"><span class="status waiting">Waiting<\/span>/)
    assert.match(markup, /href="#event-18-log" aria-label="Link to .+ by Portrait Agent at /)
    const exact = zone.formatTimestamp(at)
    assert.ok(markup.includes(`<time dateTime="${at}" title="${exact}">1m ago`))
    assert.ok(markup.includes(`by Portrait Agent at ${exact}`))
  }
})

test('ticket history shows the first evidence link and keeps additional detail together', () => {
  fixture.resources = { '/tasks/1': { data: {
    task: { id: 1, key: 'T-1', title: 'Check the CSV', state: 'done', summary_label: 'Result' },
    checklist: [], workers: [], sources: [],
  } } }
  const evidence = { label: 'Receipt', url: 'https://example.test/receipt' }
  const short = { ...selected, details: selected.headline.replace(/\.$/, ''), links: [evidence] }
  const long = { ...short, id: 19, details: selected.headline + '\n\nThe fixture included 20 sample rows.',
    links: [evidence, { label: 'Sample', url: 'https://example.test/sample' }] }
  const decision = {
    ...selected, id: 20, action: 'decide', label: 'Decision recorded', headline: 'CSV', note: 'CSV',
    context: { choice: 'CSV', request_event_id: 8 },
  }
  const historical = { ...selected, id: 21, action: 'done', label: 'Completed', headline: undefined, note: '' }
  fixture.pages = { '/tasks/1/activity': { data: { items: [short, long, decision, historical] } } }
  fixture.state = []
  const ticket = renderToStaticMarkup(React.createElement(TaskDetail, { id: 1, session: {} }))
  const [, evidenceOnly, additional, answer, fallback] = ticket.split('<li class="event-row ticket-event-row">')
  assert.doesNotMatch(evidenceOnly, /<summary>Activity details<\/summary>/)
  assert.match(evidenceOnly, /href="https:\/\/example\.test\/receipt">Receipt<\/a>/)
  assert.match(additional, /href="https:\/\/example\.test\/receipt">Receipt<\/a>.*<summary>Activity details<\/summary>.*href="https:\/\/example\.test\/sample">Sample<\/a>/s)
  assert.equal(additional.split(selected.headline).length, 2)
  assert.match(additional, /The fixture included 20 sample rows\./)
  assert.match(answer, /class="activity-result">CSV<\/p>/)
  assert.match(answer, /href="#event-8-log">Decision request<\/a>/)
  assert.doesNotMatch(answer, /Selected CSV|<strong>CSV<\/strong>/)
  assert.match(fallback, /class="activity-result">Completed<\/p>/)
  assert.doesNotMatch(fallback, /<summary>Activity details<\/summary>/)

  const feed = renderToStaticMarkup(React.createElement(EventRow, { event: short }))
  assert.doesNotMatch(feed, /ticket-event-row/)
  assert.match(feed, /<\/details><ul class="evidence-links"[^>]*><li><a href="https:\/\/example\.test\/receipt">Receipt<\/a>/)
})

test('the ticket Activity display opens available details without changing links or pagination', () => {
  const ask = {
    ...selected, id: 30, action: 'assign-human', headline: 'Choose the format', note: 'Choose the format',
    details: 'The chosen format will be used in the next export.', context: { choices: ['CSV', 'JSON'] },
  }
  const response = {
    ...selected, id: 31, action: 'decide', headline: 'CSV', note: 'CSV',
    context: { choice: 'CSV', request_event_id: 30, decision_reason: 'Analytics already imports CSV.' },
  }
  const plain = { ...selected, id: 32, details: '', links: [] }
  const recurring = { ...selected, id: 33, action: 'unpark', context: { deferred_event_id: 29 }, details: 'Resume the scheduled check.' }
  const edited = {
    ...plain, id: 34, note: '', headline: undefined,
    context: { audit: { action: 'edit-task-details', previous: { title: 'Old title' }, current: { title: 'New title' } } },
  }
  const overridden = { ...plain, id: 35, context: { transition_override: { reason: 'The updated evidence passed.' } } }
  const watcher = { ...plain, id: 36, action: 'source-event', actor: 'GitHub',
    links: [{ label: 'Check', url: 'https://example.test/check' }] }
  const initial = [response, ask, plain, edited, overridden, watcher, { ...watcher, id: 37 }]
  const render = (mode, items = initial, { knowledge = false, next_cursor = 29 } = {}) => {
    fixture.state = mode ? [mode] : []
    return renderToStaticMarkup(React.createElement(RecordActivity, {
      id: 1, task: { id: 1, key: 'T-1' }, activity: { data: { items, next_cursor }, loadMore() {} }, knowledge,
      children: React.createElement('button', { type: 'button' }, 'Record activity'),
    }))
  }

  const compact = render()
  assert.match(compact, /role="radiogroup"[^>]*aria-label="Activity display"/)
  assert.match(compact, /role="radio" aria-checked="true"[^>]*>Compact<\/button>/)
  assert.doesNotMatch(compact, /<details[^>]+open=/)
  assert.match(compact, /<summary>Activity details<\/summary>/)
  const verbose = render('verbose')
  assert.match(verbose, /role="radio" aria-checked="true"[^>]*>Verbose<\/button>/)
  for (const markup of [compact, verbose]) {
    assert.match(markup, /href="#event-30-log">Decision request<\/a>/)
    assert.match(markup, /href="#event-31-log" aria-label=/)
    assert.match(markup, /aria-label="Load more activity for T-1"/)
    assert.match(markup, /type="button">Record activity<\/button>/)
    const [, , , withoutDetails] = markup.split('<li class="event-row ticket-event-row">')
    assert.doesNotMatch(withoutDetails, /<details/)
  }
  assert.equal((verbose.match(/<details class="event-disclosure" open=""><summary>Activity details<\/summary>/g) || []).length, 2)
  assert.match(verbose, /<details class="event-disclosure" open=""><summary>What changed<\/summary>/)
  assert.match(verbose, /<details class="event-disclosure" open=""><summary>Override reason<\/summary>/)
  assert.match(verbose, /<details class="event-disclosure watcher-event-group" open=""><summary>2 matching entries<\/summary>/)
  const withOlderPage = render('verbose', [...initial, recurring], { next_cursor: null })
  assert.match(withOlderPage, /<details class="event-disclosure" open=""><summary>Previous handoff<\/summary>/)
  assert.doesNotMatch(withOlderPage, /Load more activity for T-1/)
  assert.doesNotMatch(render('compact', [...initial, recurring]), /<details[^>]+open=/)
  assert.doesNotMatch(render(null, initial, { knowledge: true }), /aria-label="Activity display"/)
})

test('ticket Activity keeps completed Reviews readable without offering Knowledge authoring', () => {
  const task = { id: 7, key: 'COURSE-7', title: 'Review the sample', state: 'parked',
    summary_label: 'Reason for parking', dri: 'Avery', links: [] }
  const review = { ...selected, id: 54, action: 'log', label: 'Goal review completed',
    headline: 'The sample passed Review.', context: { goal_occurrence: 'review:COURSE-7:2099-01-09' } }
  fixture.pages = { '/tasks/COURSE-7/activity': { data: { items: [review] } } }
  fixture.resources = { '/tasks/COURSE-7': { data: {
    task, checklist: [], sources: [], workers: [], can_stage_knowledge: true,
  } } }
  for (const kind of ['agent', 'human', 'portal']) {
    fixture.state = []
    const session = { data: { actor: { id: 'Avery', kind } } }
    const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: task.key, session }))
    assert.match(markup, /The sample passed Review\./)
    assert.match(markup, /#event-54-log/)
    assert.doesNotMatch(markup, /Stage for knowledge/)
  }
})

test('legacy Knowledge detail retains shared content and history without authoring or watch controls', () => {
  const task = { id: 7, key: 'T-7', title: 'Sample Knowledge', dri: 'Avery', record_kind: 'knowledge', links: [] }
  fixture.pages = { '/tasks/T-7/activity': { data: { items: [] } } }
  fixture.resources = { '/tasks/T-7': { data: {
    task, can_edit_details: true, can_log_activity: true, can_add_relationships: true, can_create_follow_up: true,
    checklist: [], sources: [], brief: 'Visible procedure.',
    knowledge_stages: [{ entry: task.key, source: 'T-8', staged_event_id: 31 }],
  } } }
  for (const kind of ['agent', 'human', 'portal']) {
    fixture.state = []
    const session = { data: { actor: { id: 'Avery', kind } } }
    const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: task.key, session }))
    assert.match(markup, /Visible procedure\./)
    assert.match(markup, /History/)
    assert.doesNotMatch(markup, relationshipActions)
    assert.match(markup, /Review proposal from T-8/)
    assert.match(markup, /Activity/)
    assert.doesNotMatch(markup, /Edit knowledge entry|Record Checkpoint|>Watch<\/button>/)
  }
})

test('Knowledge staging sends the selected Review and uses the returned receipt', async () => {
  const sent = []
  const states = []
  let refreshed = 0
  const props = { ticket: 'COURSE-7', sourceEvent: 54, onChanged() { refreshed++ } }
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    return { receipt: 'Knowledge stage unchanged.' }
  }
  fixture.onSetState = value => states.push(value)
  try {
    fixture.state = []
    const markup = renderToStaticMarkup(React.createElement(StageKnowledgeForm, props))
    assert.match(markup, /Knowledge entry key/)
    assert.match(markup, /Proposed replacement brief/)
    assert.doesNotMatch(markup, /type="url"|source_event/)
    fixture.state = [' T-1323 ', ' Keep the original samples.\n\nSet the new baseline. ']
    const form = directForm(StageKnowledgeForm(props))
    await form.props.onSubmit({ preventDefault() {} })
    assert.deepEqual(sent, [{
      path: '/tasks/COURSE-7/knowledge-stage',
      method: 'POST',
      body: { entry: 'T-1323', brief: 'Keep the original samples.\n\nSet the new baseline.', source_event: 54 },
    }])
    assert.ok(states.includes('Knowledge stage unchanged.'))
    assert.equal(refreshed, 1)
  } finally {
    fixture.state = []
    delete fixture.onSetState
    delete fixture.request
  }
})

test('staged work keeps separate Review links and stable identities across retries', () => {
  const goal = { entry: 'COURSE-8', source: 'COURSE-7', source_title: 'Review our methods' }
  const first = { ...goal, review_event_id: 54, source_event_id: 54 }
  const second = { ...goal, review_event_id: 58, source_event_id: 58, applied_event_id: 62 }
  const anotherEntry = { ...first, entry: 'COURSE-9' }
  const ordinary = { ...goal, source_event_id: 70 }
  const changes = [first, second, anotherEntry, ordinary]
  const keys = changeRows => StagedWork({ changes: changeRows }).props.children[1].props.children.map(row => row.key)
  const original = keys(changes)
  assert.equal(new Set(original).size, changes.length)
  assert.deepEqual(keys([{ ...first, source_event_id: 63 }, second, anotherEntry, {
    ...ordinary, source_event_id: 71, applied_event_id: 72,
  }]), original)

  const markup = renderToStaticMarkup(React.createElement(StagedWork, { changes: [first, second, ordinary] }))
  assert.match(markup, /href="[^"]*#event-54-log">Review #54<\/a>/)
  assert.match(markup, /href="[^"]*#event-58-log">Review #58<\/a>/)
  assert.match(markup, /href="[^"]*#event-62-log">Applied<\/a>/)
  assert.match(markup, /href="[^"]*#event-70-log">Source event<\/a>/)
})

test('review stages describe queue and ticket state without changing ownership controls', () => {
  const base = { id: 7, key: 'T-7', title: 'Review exports', dri: 'alex', dri_profile: { name: 'Alex' },
    note: 'Check the format.', summary_label: 'Next step', stage: 'agent_review', return_owner: 'owner-id',
    return_owner_profile: { name: 'Taylor' }, event_id: 41 }
  fixture.pages = {}
  function detail(task, actor) {
    fixture.resources = { '/tasks/T-7': { data: { task, checklist: [], sources: [], workers: [],
      ownership_actions: ['reassign'] } } }
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskDetail, { id: task.key, session: { data: { actor } } }))
  }
  for (const [state, stage, label] of [
    ['ready', 'agent_review', 'Ready for agent review'], ['in_progress', 'agent_review', 'Reviewing'],
    ['ready', 'implementation', 'Ready · Implementation'], ['in_progress', 'implementation', 'Implementing'],
    ['waiting', 'agent_review', 'Waiting · Agent review'], ['parked', 'implementation', 'Parked · Implementation'],
    ['in_progress', undefined, 'In progress'], ['done', 'implementation', 'Done'],
  ]) {
    const task = { ...base, state, stage }
    for (const markup of [renderToStaticMarkup(React.createElement(TaskRow, { task })),
      detail(task), detail(task, { id: 'alex', kind: 'agent' })]) {
      assert.ok(markup.includes(`class="status ${state}">${label}</span>`))
      assert.doesNotMatch(markup, /Change ownership|owner-id/)
    }
  }
  assert.match(detail({ ...base, state: 'ready' }), /Return to.*Taylor/)
  assert.match(renderToStaticMarkup(React.createElement(TaskRow, { task: { ...base, state: 'ready' },
    showStatus: false })), />Agent review<\/span>/)
  const question = { ...base, state: 'human_review', decision_request_id: 41, waiting_on: 'sam',
    context: { choices: ['CSV', 'JSON'], review_needed: 'A person sets policy.',
      recommendation: 'Prefer CSV.', delay_cost: 'Exports will wait.' } }
  const message = detail(question, { kind: 'human', id: 'sam' })
  assert.match(message, /A person sets policy.*Prefer CSV.*Exports will wait.*decision-choice.*CSV.*JSON.*Other/s)
})

test('a task with no owner shows Unassigned in the queue and detail at any open state', () => {
  const task = { id: 7, key: 'COURSE-7', title: 'Review the sample', note: 'Check the rows.', priority: 'high',
    summary_label: 'Next step', dri: '', dri_profile: null, links: [] }
  function detail(record) {
    fixture.resources = { '/tasks/COURSE-7': { data: { checklist: [], sources: [], workers: [], ...record } } }
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskDetail, { id: task.key, session: {} }))
  }
  fixture.pages = { '/assignees': () => assert.fail('the closed disclosure must not load agents') }
  for (const state of ['ready', 'parked', 'waiting', 'human_review']) {
    const unassigned = { ...task, state }
    fixture.state = []
    const row = renderToStaticMarkup(React.createElement(TaskRow, { task: unassigned }))
    assert.match(row, /class="assignee">Unassigned<\/span>/)
    assert.match(detail({ task: unassigned, ownership_actions: [] }), /class="assignee">Unassigned<\/span>/)
    assert.doesNotMatch(row, /#dri=/)
  }
  const readOnly = detail({ task: { ...task, state: 'ready' }, ownership_actions: [] })
  assert.doesNotMatch(readOnly, /Change ownership|#dri=/)
  const allowed = detail({ task: { ...task, state: 'ready' }, ownership_actions: ['reassign'] })
  assert.match(allowed, /class="assignee">Unassigned<\/span>/)
  assert.doesNotMatch(allowed, /Change ownership|#dri=/)
})

test('Open for feedback composes with list and Kanban scope and suppresses unfiltered counts', () => {
  const calls = []
  fixture.resources = {}
  fixture.pages = { '/tasks': filters => {
    calls.push(queryPath('/tasks', filters))
    return { data: { items: [] } }
  } }
  for (const layout of ['list', 'kanban']) {
    for (const allProjects of [false, true]) {
      fixture.state = [{}, false]
      const markup = renderToStaticMarkup(React.createElement(WorkQueue, {
        layout, project: 'T', allProjects, overview: { counts: { done: 18 } },
        filters: { state: 'done', open_for_feedback: true, dri: 'Avery' }, listStates: ['done'],
      }))
      assert.match(markup, /type="checkbox" checked=""\/>Open for feedback/)
      assert.doesNotMatch(markup, /Done \(18\)/)
      assert.equal(calls.length, 1)
      const params = new URLSearchParams(calls.pop().split('?')[1])
      assert.equal(params.get('open_for_feedback'), 'true')
      assert.equal(params.get('dri'), 'Avery')
      assert.equal(params.get('state'), 'done')
      assert.equal(params.get('project'), allProjects ? null : 'T')
      assert.equal(params.get('scope'), allProjects ? 'all' : null)
    }
  }
})

test('the Unassigned filter applies to list and Kanban without sending an owner', () => {
  const calls = []
  fixture.pages = { '/tasks': filters => {
    calls.push(queryPath('/tasks', filters))
    return { data: { items: [] } }
  } }
  const props = {
    filters: { state: 'ready', dri: 'Avery', unassigned: true, waiting_on: 'Sample blocker' },
    listStates: ['ready'],
    overview: { owners: ['unassigned'] },
    waitingLabel: 'Sample blocker',
    project: 'COURSE',
  }
  for (const layout of ['list', 'kanban']) {
    fixture.state = [{}, false]
    const markup = renderToStaticMarkup(React.createElement(WorkQueue, { ...props, layout }))
    assert.match(markup, /value="unassigned" selected="">Unassigned<\/option>/)
    assert.match(markup, /value="owner:unassigned">unassigned<\/option>/)
    assert.equal(calls.length, 1)
    const params = new URLSearchParams(calls.pop().split('?')[1])
    assert.equal(params.get('unassigned'), 'true')
    assert.equal(params.has('dri'), false)
    assert.equal(params.get('project'), 'COURSE')
    assert.equal(params.get('state'), 'ready')
    assert.equal(params.get('order'), 'priority')
    assert.equal(params.get('waiting_on'), 'Sample blocker')
  }
})

test('Closed is a distinct filter and Kanban column when the board supports it', () => {
  const calls = []
  fixture.resources = {}
  fixture.pages = { '/tasks': filters => {
    calls.push(filters.state)
    return { data: { items: [] } }
  } }
  for (const layout of ['list', 'kanban']) {
    fixture.state = [{}, false]
    const filtered = renderToStaticMarkup(React.createElement(WorkQueue, {
      filters: { state: 'closed' }, listStates: ['closed'],
      overview: { counts: { done: 2, closed: 0 } }, project: 'T', layout,
    }))
    assert.match(filtered, layout === 'list' ? /type="checkbox" checked=""\/>Closed \(0\)<\/label>/
      : /value="closed" selected="">Closed \(0\)<\/option>/)
    assert.deepEqual(calls.splice(0), [layout === 'list' ? ['closed'] : 'closed'])
  }
  fixture.state = [{}, false]
  const all = renderToStaticMarkup(React.createElement(WorkQueue, {
    filters: {}, overview: { counts: { closed: 1 } }, project: 'T', layout: 'kanban',
  }))
  assert.match(all, /<h3\b[^>]*id="kanban-closed"[^>]*>Closed<\/h3>/)
  assert.equal(calls.splice(0).filter(state => state === 'closed').length, 1)

  fixture.state = [{}, true]
  const phone = renderToStaticMarkup(React.createElement(WorkQueue, {
    filters: {}, overview: { counts: { closed: 1 } }, project: 'T', layout: 'kanban', phoneColumn: 'closed',
  }))
  assert.match(phone, /value="closed" selected="">Closed<\/option>/)
  assert.match(phone, /<h3\b[^>]*id="kanban-closed"[^>]*>Closed<span class="kanban-count"> \(1\)<\/span><\/h3>/)
  assert.deepEqual(calls.splice(0), ['closed'])

  fixture.state = [{}, true]
  const byOwner = renderToStaticMarkup(React.createElement(WorkQueue, {
    filters: { dri: 'Avery' }, overview: { counts: { closed: 1 } }, project: 'T', layout: 'kanban', phoneColumn: 'closed',
  }))
  assert.match(byOwner, /<h3\b[^>]*id="kanban-closed"[^>]*>Closed<\/h3>/)
  assert.deepEqual(calls.splice(0), ['closed'])

  fixture.state = [{}, false]
  const olderBoard = renderToStaticMarkup(React.createElement(WorkQueue, {
    filters: {}, overview: { counts: { done: 2 } }, project: 'T', layout: 'kanban',
  }))
  assert.doesNotMatch(olderBoard, /kanban-closed|value="closed"/)
  assert.ok(!calls.includes('closed'))
})

test('closed tickets show their reason and related ticket without workflow controls', () => {
  const context = { closure: { related: 'COURSE-2' } }
  const task = {
    id: 7, key: 'COURSE-7', title: 'Duplicate sample', state: 'done', display_state: 'closed',
    note: 'The other ticket tracks the same work.', context, links: [],
  }
  fixture.state = []
  const row = renderToStaticMarkup(React.createElement(TaskRow, { task }))
  assert.match(row, /class="status closed">Closed<\/span>/)
  assert.match(row, /The other ticket tracks the same work\./)
  assert.match(row, /href="#task-COURSE-2"><span class="ticket-id">COURSE-2<\/span>/)
  for (const [state, displayState, canClose, actions] of [
    ['done', 'closed', true, ['reopen']], ['done', undefined, true, ['reopen']],
    ['ready', undefined, false, []], ['ready', undefined, true, []],
  ]) {
    fixture.resources = { '/tasks/COURSE-7': { data: {
      task: { ...task, state, display_state: displayState, context: displayState ? context : {} },
      can_close: canClose, ownership_actions: actions, can_assign_on_reopen: true, checklist: [], sources: [], workers: [],
    } } }
    fixture.pages = {}
    fixture.state = []
    const detail = renderToStaticMarkup(React.createElement(TaskDetail, { id: task.key, session: {} }))
    if (displayState) {
      assert.match(detail, /aria-label="Closure reason" id="ticket-outcome"><h2>Closure reason<\/h2>/)
      assert.match(detail, /href="#task-COURSE-2"/)
    }
    assert.doesNotMatch(detail, /<summary>(?:Close task|Reopen ticket)<\/summary>/)
  }
  const event = { ...selected, action: 'update', label: 'Closed', context, note: task.note, headline: task.note }
  for (const ticketActivity of [false, true]) {
    const activity = renderToStaticMarkup(React.createElement(EventRow, { event, ticketActivity }))
    assert.match(activity, /aria-label="Closed" title="Closed"><svg[^>]*class="lucide lucide-x"/)
    assert.match(activity, /The other ticket tracks the same work\./)
    assert.match(activity, /href="#task-COURSE-2"/)
  }
})

test('closing a task submits its reason and optional related ticket and retains the draft on error', async () => {
  const task = { id: 7, key: 'COURSE-7', state: 'ready' }
  const sent = []
  const updates = []
  let fail = false
  let changed = 0
  const props = { task, onChanged: () => { changed += 1 } }
  const event = { preventDefault() {} }
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    if (fail) throw new Error('The related ticket could not be found.')
  }
  fixture.onSetState = value => updates.push(value)
  function form(reason, related, saving = false) {
    fixture.state = [reason, related, saving, null]
    return directForm(TaskClosure(props))
  }
  try {
    await form('   ', 'COURSE-1').props.onSubmit(event)
    await form('The work was dropped.', '', true).props.onSubmit(event)
    assert.equal(sent.length, 0)
    await form('  The work was dropped.  ', ' ').props.onSubmit(event)
    assert.equal(changed, 1)
    fail = true
    updates.length = 0
    await form('Duplicate work.', ' COURSE-1 ').props.onSubmit(event)
    assert.deepEqual(sent, [
      { path: '/tasks/COURSE-7/closure', method: 'POST', body: { reason: 'The work was dropped.' } },
      { path: '/tasks/COURSE-7/closure', method: 'POST', body: { reason: 'Duplicate work.', related: 'COURSE-1' } },
    ])
    assert.equal(changed, 1)
    assert.deepEqual(updates, [true, null, { error: true, text: 'The related ticket could not be found.' }, false])
    fixture.state = ['Duplicate work.', ' COURSE-1 ', false, updates[2]]
    const failed = renderToStaticMarkup(React.createElement(TaskClosure, props))
    assert.match(failed, /data-reload-blocked="true"/)
    assert.match(failed, /Duplicate work\.<\/textarea>/)
    assert.match(failed, /value=" COURSE-1 "/)
    assert.match(failed, /role="alert">The related ticket could not be found\./)
  } finally {
    delete fixture.request
    delete fixture.onSetState
  }
})

test('editing task details sends only changed fields and keeps the draft if the save fails', async () => {
  const sent = []
  const updates = []
  let changed = 0
  const props = { task: { id: 7, key: 'COURSE-7', title: 'Keep the title' }, brief: 'Old brief',
    onChanged: () => { changed += 1 } }
  const event = { preventDefault() {} }
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    if (sent.length === 2) throw new Error('The edit could not be saved.')
  }
  fixture.onSetState = value => updates.push(value)
  function form(draft, reason) {
    fixture.state = [draft, reason, false, null]
    return directForm(TaskDetailsEdit(props))
  }
  try {
    await form({ brief: '' }, ' ').props.onSubmit(event)
    assert.equal(sent.length, 0)
    await form({ brief: '' }, 'Clear the old instructions.').props.onSubmit(event)
    assert.equal(changed, 1)
    updates.length = 0
    await form({ title: 'Corrected title' }, 'Correct the scope.').props.onSubmit(event)
    assert.deepEqual(sent, [
      { path: '/tasks/COURSE-7/details', method: 'POST', body: { brief: '', reason: 'Clear the old instructions.' } },
      { path: '/tasks/COURSE-7/details', method: 'POST', body: { title: 'Corrected title', reason: 'Correct the scope.' } },
    ])
    assert.deepEqual(updates, [true, null, { error: true, text: 'The edit could not be saved.' }, false])
    fixture.state = [{ title: 'Corrected title' }, 'Correct the scope.', false, updates[2]]
    const failed = renderToStaticMarkup(React.createElement(TaskDetailsEdit, props))
    assert.match(failed, /value="Corrected title"/)
    assert.match(failed, /role="alert">The edit could not be saved\./)
  } finally {
    delete fixture.request
    delete fixture.onSetState
  }
})

test('title edits submit longer titles intact and preserve unchanged older titles', async () => {
  const original = 'x'.repeat(85)
  const longer = 'Verify the mounted review page on phone and desktop after the rollout'
  const props = { task: { id: 8, key: 'T-8', title: original }, brief: 'Old brief', onChanged() {} }
  const sent = []
  fixture.request = async (_, options) => sent.push(options.body)
  const event = { preventDefault() {} }
  const edit = async draft => {
    fixture.state = [draft, 'Clarify the scope.', false, null]
    const markup = renderToStaticMarkup(React.createElement(TaskDetailsEdit, props))
    fixture.state = [draft, 'Clarify the scope.', false, null]
    const form = directForm(TaskDetailsEdit(props))
    await form.props.onSubmit(event)
    return markup
  }
  try {
    assert.match(await edit({ brief: 'New brief' }), new RegExp(original))
    const edited = await edit({ title: longer })
    assert.match(edited, /<button type="submit">Save details<\/button>/)
    assert.doesNotMatch(edited, /aria-invalid="true"|Keep the title to 60 characters/)
    assert.deepEqual(sent, [
      { brief: 'New brief', reason: 'Clarify the scope.' },
      { title: longer, reason: 'Clarify the scope.' },
    ])
  } finally {
    delete fixture.request
  }
})

test('the Tag filter uses the current project in both task layouts', () => {
  const calls = []
  fixture.resources = {
    '/tags?project=COURSE': { data: { tags: ['reflection', 'validation'] } },
    '/tags?project=T': { data: { tags: ['release'] } },
  }
  fixture.pages = { '/tasks': filters => {
    calls.push(queryPath('/tasks', filters))
    return { data: { items: [] } }
  } }
  const props = { filters: { state: 'ready', tag: { project: 'COURSE', name: 'reflection' } } }
  for (const layout of ['list', 'kanban']) {
    for (const project of ['COURSE', 'T']) {
      fixture.state = [{}, false]
      const markup = renderToStaticMarkup(React.createElement(WorkQueue, { ...props, project, layout }))
      assert.match(markup, /<label>Tag<select>/)
      assert.equal(calls.length, 1)
      const params = new URLSearchParams(calls.pop().split('?')[1])
      assert.equal(params.get('project'), project)
      assert.equal(params.get('tag'), project === 'COURSE' ? 'reflection' : null)
      if (project === 'COURSE') {
        assert.match(markup, /value="reflection" selected=""/)
        assert.match(markup, /value="validation"/)
      } else {
        assert.match(markup, /value="" selected="">All tags/)
        assert.doesNotMatch(markup, /reflection|validation/)
      }
    }
  }
})

test('ticket tags remain visible and old ticket links still return to the current project', () => {
  const task = { id: 7, key: 'COURSE-2', title: 'Review the sample', state: 'ready',
    summary_label: 'Next step', tags: ['reflection'] }
  fixture.resources = { '/tasks/7': { data: {
    task, tag_editable: true, checklist: [], sources: [], workers: [],
    move_destinations: [{ prefix: 'LAB', title: 'Research Lab' }],
  } } }
  fixture.pages = {}
  for (const kind of ['agent', 'human', 'portal']) {
    fixture.state = []
    const session = { data: { actor: { kind, id: 'Avery' } } }
    const markup = renderToStaticMarkup(React.createElement(TaskDetail, { id: 7, session }))
    assert.match(markup, /<dt>Tags<\/dt><dd>reflection<\/dd>/)
    assert.match(markup, /href="#project=COURSE"[^>]*>.*?<span>Back to Tasks<\/span>/)
    assert.doesNotMatch(markup, /Remove tag|Add tag|Move to another project/)
  }
})

test('project move uses the current ticket key and retains the selection when the server rejects it', async () => {
  const task = { id: 7, key: 'COURSE-2' }
  const destinations = [{ prefix: 'T', title: 'Main Board' }, { prefix: 'LAB', title: 'Research Lab' }]
  const sent = []
  const moved = []
  const updates = []
  const props = { task, destinations, onMoved: (...args) => moved.push(args) }
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    if (options.body.project === 'LAB') throw new Error('You can no longer move this ticket to LAB.')
    return { key: 'T-7', previous: task.key, receipt: 'Moved to T-7.' }
  }
  fixture.onSetState = value => updates.push(value)
  function form(project, moving) {
    fixture.state = [project, moving, null]
    return directForm(TaskProjectMove(props))
  }
  const event = { preventDefault() {} }
  try {
    await form('NONE', false).props.onSubmit(event)
    await form('LAB', true).props.onSubmit(event)
    assert.deepEqual(sent, [])
    await form('LAB', false).props.onSubmit(event)
    assert.deepEqual(updates, [true, null, 'You can no longer move this ticket to LAB.', false])
    assert.deepEqual(moved, [])
    fixture.state = ['LAB', false, updates[2]]
    const failed = renderToStaticMarkup(React.createElement(TaskProjectMove, props))
    assert.match(failed, /value="LAB" selected="">Research Lab \(LAB\)<\/option>/)
    assert.match(failed, /role="alert">You can no longer move this ticket to LAB\.<\/p>/)
    await form('T', false).props.onSubmit(event)
    assert.deepEqual(sent, ['LAB', 'T'].map(project => ({
      path: '/tasks/COURSE-2/project', method: 'POST', body: { project },
    })))
    assert.deepEqual(moved, [['#task-7', 'Moved to T-7.']])
  } finally {
    delete fixture.request
    delete fixture.onSetState
  }
})

test('tag edits use the exact ticket route and retain an invalid or unsaved draft', async () => {
  const task = { id: 7, key: 'COURSE-7', tags: ['reflection'] }
  const sent = []
  const updates = []
  let changed = 0
  let fail = false
  fixture.request = async (path, request) => {
    sent.push({ path, ...request })
    if (fail) throw new Error('Tag could not be saved.')
  }
  fixture.onSetState = value => updates.push(value)
  const props = { task, editable: true, onChanged: () => { changed += 1 } }
  const event = { preventDefault() {} }
  function controls(draft) {
    fixture.state = [draft, false, null]
    const [list, form] = TaskTags(props).props.children
    const remove = list.props.children[0].props.children[1]
    return { remove, form }
  }

  try {
    await controls('two words').form.props.onSubmit(event)
    assert.equal(sent.length, 0)
    assert.equal(updates[0].error, true)
    await controls(' Release-Review ').form.props.onSubmit(event)
    await controls('').remove.props.onClick()
    assert.equal(changed, 2)
    assert.deepEqual(sent, [
      { path: '/tasks/COURSE-7/tags', method: 'POST', body: { tag: 'release-review', action: 'add' } },
      { path: '/tasks/COURSE-7/tags', method: 'POST', body: { tag: 'reflection', action: 'remove' } },
    ])

    fail = true
    updates.length = 0
    await controls('release-review').form.props.onSubmit(event)
    assert.equal(changed, 2)
    assert.deepEqual(updates, [true, null, { error: true, text: 'Tag could not be saved.' }, false])
    fixture.state = ['release-review', false, updates[2]]
    const failure = renderToStaticMarkup(React.createElement(TaskTags, props))
    assert.match(failure, /value="release-review"/)
    assert.match(failure, /role="alert">Tag could not be saved\./)
  } finally {
    delete fixture.request
    delete fixture.onSetState
  }
})

test('ownership forms post allowed changes and keep the reason and owner after failure', async () => {
  const owner = 'raft:agent:fixture-target'
  const human = 'raft:human:fixture-human'
  const task = { id: 7, key: 'COURSE-7', state: 'in_progress', dri: 'raft:agent:fixture-owner' }
  const reason = '  Hand off the sample review.  '
  const sent = []
  const updates = []
  let fail = false
  let changed = 0
  let directoryReads = 0
  fixture.pages = { '/assignees': filters => {
    assert.deepEqual(filters, { project: 'COURSE' })
    directoryReads += 1
    return { data: { items: [
      { kind: 'agent', name: 'Sample Reviewer', id: owner },
      { kind: 'agent', name: 'Original Owner', id: task.dri },
      { kind: 'agent', name: 'raft:agent:missing-name', id: 'raft:agent:missing-name' },
      { kind: 'human', name: 'Sample Reviewer', id: human },
    ] } }
  } }
  fixture.request = async (path, request) => {
    sent.push({ path, ...request })
    if (fail) throw new Error('The task changed. Try again.')
  }
  fixture.onSetState = value => updates.push(value)
  const props = action => ({ task, actions: [action], project: 'COURSE', onChanged: () => { changed += 1 } })
  function form(action, draftOwner, draftReason) {
    fixture.state = [true, '', draftOwner, draftReason, false, null]
    const screen = TaskOwnership(props(action))
    return directForm(screen)
  }
  const event = { preventDefault() {} }
  try {
    await form('unassign', owner, '   ').props.onSubmit(event)
    await form('reassign', '', reason).props.onSubmit(event)
    assert.equal(sent.length, 0)
    assert.equal(directoryReads, 1)

    await form('unassign', owner, reason).props.onSubmit(event)
    await form('reopen', owner, reason).props.onSubmit(event)
    await form('reassign', human, reason).props.onSubmit(event)
    assert.equal(changed, 3)

    fail = true
    updates.length = 0
    await form('reassign', owner, reason).props.onSubmit(event)
    assert.deepEqual(sent, [
      { path: '/tasks/COURSE-7/ownership', method: 'POST', body: { action: 'unassign', reason: reason.trim() } },
      { path: '/tasks/COURSE-7/ownership', method: 'POST', body: { action: 'reopen', reason: reason.trim(), owner } },
      { path: '/tasks/COURSE-7/ownership', method: 'POST', body: { action: 'reassign', reason: reason.trim(), owner: human } },
      { path: '/tasks/COURSE-7/ownership', method: 'POST', body: { action: 'reassign', reason: reason.trim(), owner } },
    ])
    assert.equal(changed, 3)
    assert.deepEqual(updates, [true, null, { error: true, text: 'The task changed. Try again.' }, false])
    fixture.state = [true, '', owner, reason, false, updates[2]]
    const failed = renderToStaticMarkup(React.createElement(TaskOwnership, props('reassign')))
    assert.match(failed, /data-reload-blocked="true"/)
    assert.match(failed, /role="alert">The task changed\. Try again\./)
    assert.ok(failed.includes(reason))
    assert.match(failed, /selected="">Sample Reviewer \(DRI\)<\/option>/)
    assert.match(failed, /Sample Reviewer \(Person\)<\/option>/)
    assert.doesNotMatch(failed, /Original Owner|raft:agent:missing-name|>raft:/)
  } finally {
    delete fixture.request
    delete fixture.onSetState
  }
})

test('the peer ownership advisory is described before saving a Reassign', () => {
  const task = { id: 7, key: 'COURSE-7', state: 'waiting', dri: 'raft:agent:fixture-owner' }
  const advisory = 'You are changing an assignment currently owned by another person.'
  function render(actions, reassignAdvisory = advisory) {
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskOwnership, {
      task, actions, project: 'COURSE', reassignAdvisory,
    }))
  }
  assert.match(render(['reassign']), /id="reassign-advisory-COURSE-7" role="note">You are changing an assignment/)
  assert.match(render(['reassign']), /aria-describedby="reassign-advisory-COURSE-7"/)
  assert.doesNotMatch(render(['unassign']), /You are changing an assignment|aria-describedby=/)
  assert.doesNotMatch(render(['reassign'], ''), /You are changing an assignment|aria-describedby=/)
})

test('a writer reopens with the current owner and explicitly retries a warning with a reason', async () => {
  const task = { id: 7, key: 'COURSE-7', state: 'done', dri: 'raft:agent:fixture-owner' }
  const props = { task, actions: ['reopen'], project: 'COURSE', canAssignOnReopen: false, onChanged() {} }
  const event = { preventDefault() {} }
  const expected = { path: '/tasks/COURSE-7/ownership', method: 'POST', body: { action: 'reopen', reason: 'The work needs another pass.' } }
  const sent = []
  const updates = []
  fixture.pages = { '/assignees': () => assert.fail('Peer reopen should not load the owner picker') }
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    if (sent.length === 1) throw Object.assign(new Error('This ticket belongs to another DRI.'), {
      status: 409, code: 'TRANSITION_CONFIRMATION_REQUIRED',
    })
  }
  fixture.onSetState = value => updates.push(value)
  function draft(feedback = null, forceReason = '') {
    fixture.state = [true, '', '', 'The work needs another pass.', false, feedback, forceReason]
    return React.createElement(TaskOwnership, props)
  }
  try {
    const initial = draft()
    const html = renderToStaticMarkup(initial)
    assert.match(html, /<summary>Reopen ticket<\/summary>/)
    assert.doesNotMatch(html, /New owner|Apply override/)

    function form(feedback, reason) {
      return React.Children.toArray(TaskOwnership(draft(feedback, reason).props).props.children)
        .find(child => child.type === 'form')
    }
    function controls(currentForm) {
      const feedback = React.Children.toArray(currentForm.props.children).find(child => child.type === TransitionFeedback)
      return React.Children.toArray(TransitionFeedback(feedback.props).props.children)
        .flatMap(child => child.type === React.Fragment ? React.Children.toArray(child.props.children) : child)
    }

    await form().props.onSubmit(event)
    assert.deepEqual(sent, [expected])
    const warning = updates[2]
    const warned = renderToStaticMarkup(draft(warning))
    assert.match(warned, /role="alert">This ticket belongs to another DRI\./)
    assert.match(warned, /Reason for overriding the warning/)
    assert.match(warned, /type="button" disabled="">Apply override<\/button>/)

    const missingReason = form(warning, '  ')
    await missingReason.props.onSubmit(event)
    await controls(missingReason).find(child => child.props.children === 'Apply override').props.onClick()
    assert.deepEqual(sent, [expected])

    const retry = controls(form(warning, '  Verified the regression in review.  '))
      .find(child => child.props.children === 'Apply override')
    assert.equal(retry.props.disabled, false)
    await retry.props.onClick()
    assert.deepEqual(sent, [expected, { ...expected,
      body: { ...expected.body, force: true, force_reason: 'Verified the regression in review.' },
    }])
  } finally {
    delete fixture.request
    delete fixture.onSetState
  }
})

test('a pending Ask advisory holds the exact draft for an override with a reason', async () => {
  const path = '/tasks/COURSE-7/needs-you'
  const body = {
    kind: 'attention', recipient: 'raft:human:fixture', reason: 'Choose the date.',
    options: ['Monday'], selection_mode: 'single', request_key: 'pending-ask-fixture',
  }
  const message = 'This person already has an unanswered Ask on this ticket.'
  const sent = []
  let feedback
  let changed = 0
  const onChanged = () => { changed += 1 }
  fixture.onSetState = value => {
    if (value?.error) feedback = value
  }
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    if (sent.length === 1) throw Object.assign(new Error(message), {
      status: 409, code: 'ASK_ALREADY_PENDING',
    })
  }
  function mutation(reason = '') {
    fixture.state = [false, feedback ?? null, reason]
    return useTransitionRequest(onChanged)
  }
  try {
    await mutation().submit(path, body)
    assert.equal(changed, 0)
    const held = mutation()
    assert.equal(held.blocked, true)
    const reply = renderToStaticMarkup(React.createElement(TransitionFeedback, { mutation: held }))
    assert.ok(reply.includes(message))
    assert.match(reply, /Reason for sending anyway/)
    assert.match(reply, /disabled="">Send anyway<\/button>/)
    assert.match(reply, />Back to draft<\/button>/)
    await held.retry()
    assert.deepEqual(sent, [{ path, method: 'POST', body }])

    await mutation('  Send this time-sensitive follow-up.  ').retry()
    assert.equal(changed, 1)
    assert.deepEqual(sent[1], {
      path, method: 'POST', body: { ...body, force: true, force_reason: 'Send this time-sensitive follow-up.' },
    })
  } finally {
    delete fixture.request
    delete fixture.onSetState
  }
})

test('a Park advisory shows the exact suggested revisit and retries only the confirmed draft', async t => {
  const path = '/tasks/T-7/parking'
  const body = { note: 'Check the export.', at: '2030-04-01T14:01:23', time_zone: 'America/Los_Angeles' }
  const latest = '2030-04-01T21:00:23Z'
  const code = 'PARK_ADVISORY_CONFIRMATION_REQUIRED'
  const message = `Suggested latest revisit: ${latest}.`
  t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({
    code, error: message, suggested_latest_at: latest,
  }), { status: 409 }))
  let warning
  try {
    await boardRequest(path, { body })
    assert.fail('An above-limit Park must require confirmation.')
  } catch (error) {
    warning = error
  }
  assert.equal(warning.suggestedLatestAt, latest)

  const sent = []
  let feedback
  let changed = 0
  fixture.onSetState = value => {
    if (value?.pendingRequest || value === null) feedback = value
  }
  fixture.request = async (...args) => {
    sent.push(args)
    if (sent.length === 1) throw warning
  }
  const onChanged = () => { changed += 1 }
  function mutation() {
    fixture.state = [false, feedback ?? null, '']
    return useTransitionRequest(onChanged)
  }
  try {
    await mutation().submit(path, body)
    const held = mutation()
    assert.equal(held.blocked, true)
    assert.equal(changed, 0)
    const markup = renderToStaticMarkup(React.createElement(TimeZoneContext.Provider, {
      value: createTimeZoneFormatters('America/Los_Angeles'),
    }, React.createElement(TransitionFeedback, { mutation: held })))
    assert.match(markup, /2030-04-01 at 2:00:23 PM PDT/)
    assert.ok(markup.includes(`dateTime="${latest}"`))
    assert.match(markup, /Keep later time/)
    assert.match(markup, /Change time/)
    await held.retry()
    assert.equal(changed, 1)
    assert.deepEqual(sent, [
      [path, { method: 'POST', body }],
      [path, { method: 'POST', body: { ...body, confirm_long_park: true } }],
    ])
  } finally {
    delete fixture.request
    delete fixture.onSetState
  }
})

test('text and workflow confirmations each add only their own override in either order', async () => {
  const note = '# Full draft\n\n' + 'Keep this paragraph.\n\n'.repeat(210)
  const reason = 'Evidence confirms the transition.'
  const props = { task: { id: 7, key: 'COURSE-7' }, actions: ['update'], onChanged() {} }
  const textWarning = Object.assign(new Error('Text is long.'), {
    status: 400, code: 'TEXT_LENGTH_CONFIRMATION_REQUIRED', limit: 4000,
  })
  const workflowWarning = Object.assign(new Error('Review the workflow warning.'), {
    status: 409, code: 'TRANSITION_CONFIRMATION_REQUIRED',
  })
  fixture.directContext = { timeZone: 'America/Los_Angeles' }
  let feedback
  fixture.onSetState = value => {
    if (value?.pendingRequest) feedback = value
  }
  function form(warning = null) {
    fixture.state = ['', note, 'ticket', '', '', '', false, warning, reason]
    return directForm(TaskTransition(props))
  }
  function confirm(warning) {
    const feedbackNode = React.Children.toArray(form(warning).props.children)
      .find(child => child.type === TransitionFeedback)
    const controls = React.Children.toArray(TransitionFeedback(feedbackNode.props).props.children)
      .flatMap(child => child.type === React.Fragment ? React.Children.toArray(child.props.children) : child)
    const label = warning.confirmTextLength ? 'Keep full text' : 'Apply override'
    return controls.find(child => child.props.children === label).props.onClick()
  }
  try {
    for (const warnings of [[textWarning, workflowWarning], [workflowWarning, textWarning]]) {
      const sent = []
      fixture.request = async (path, options) => {
        assert.equal(path, '/tasks/COURSE-7/transition')
        sent.push(options.body)
        const warning = warnings[sent.length - 1]
        if (warning) throw warning
      }
      await form().props.onSubmit({ preventDefault() {} })
      await confirm(feedback)
      await confirm(feedback)
      const original = { transition: 'update', note: note.trim() }
      const workflow = { force: true, force_reason: reason }
      assert.deepEqual(sent, [
        original,
        { ...original, ...(warnings[0] === textWarning ? { force_text: true } : workflow) },
        { ...original, ...workflow, force_text: true },
      ])
    }
  } finally {
    delete fixture.request
    delete fixture.onSetState
    delete fixture.directContext
  }
})

test('the board client retains the exact wait cycle challenge from a conflict', async t => {
  const path = ['COURSE-7', 'restricted ticket', 'COURSE-7']
  const escalation = { prerequisite_ticket: 'COURSE-2', source_event: 8, note: 'Which ticket should move?' }
  t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({
    code: 'WAIT_DEPENDENCY_CYCLE', error: 'This wait would create a cycle.', path, escalation,
  }), { status: 409 }))
  await assert.rejects(boardRequest('/tasks/COURSE-7/transition', { body: { transition: 'wait' } }), {
    status: 409, code: 'WAIT_DEPENDENCY_CYCLE', message: 'This wait would create a cycle.', waitCycle: { path, escalation },
  })
})

test('a wait cycle asks the project owner only after explicit submission and delivery confirmation', async () => {
  let changed = 0
  const props = { task: { id: 7, key: 'COURSE-7' }, actions: ['wait'], onChanged() { changed += 1 } }
  const event = { preventDefault() {} }
  const cycle = {
    path: ['COURSE-7', 'restricted ticket', 'COURSE-7'],
    escalation: {
      prerequisite_ticket: 'COURSE-2', source_event: 8, recipient: { name: 'Avery' },
      prompt: 'Use the project’s escalation guide.', note: 'Which ticket should move?',
    },
  }
  const sent = []
  const feedbacks = []
  fixture.directContext = { timeZone: 'America/Los_Angeles' }
  fixture.onSetState = value => {
    if (value?.error) feedbacks.push(value)
  }
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    if (sent.length === 1) throw Object.assign(new Error('This wait would create a cycle.'), {
      status: 409, code: 'WAIT_DEPENDENCY_CYCLE', waitCycle: cycle,
    })
    if (sent.length === 2) throw Object.assign(new Error('Verify delivery.'), {
      status: 409, code: 'confirm_peer_delivery',
    })
  }
  function components(feedback = null) {
    fixture.state = ['', 'Check output.', 'ticket', 'COURSE-2', '', '', false, feedback]
    return React.Children.toArray(TaskTransition(props).props.children)
  }
  function render(feedback) {
    fixture.state = ['', 'Check output.', 'ticket', 'COURSE-2', '', '', false, feedback]
    return renderToStaticMarkup(React.createElement(TaskTransition, props))
  }
  function questionForm(question, feedback = null) {
    fixture.state = ['  Break the cycle by moving COURSE-2 first?  ', false, feedback]
    return question.type(question.props)
  }
  try {
    await components().find(node => node.type === 'form').props.onSubmit(event)
    const cycleFeedback = feedbacks[0]
    assert.equal(sent.length, 1)
    const markup = render(cycleFeedback)
    assert.match(markup, /role="alert">This wait would create a cycle\./)
    assert.match(markup, /COURSE-7 → restricted ticket → COURSE-7/)
    assert.match(markup, /Ask the project owner \(Avery\)\./)
    assert.ok(markup.includes(cycle.escalation.prompt))
    assert.match(markup, /<textarea[^>]*>Which ticket should move\?<\/textarea>/)
    assert.match(markup, /Back to wait draft/)
    assert.doesNotMatch(markup, /Send anyway/)
    assert.doesNotMatch(render({ ...cycleFeedback, waitCycle: { ...cycle, escalation: null } }), /Send question/)

    const nodes = components(cycleFeedback)
    await nodes.find(node => node.type === 'form').props.onSubmit(event)
    assert.equal(sent.length, 1)
    const question = nodes.find(node => node.props.escalation)
    await questionForm(question).props.onSubmit(event)
    assert.equal(changed, 0)
    const warning = React.Children.toArray(questionForm(question, feedbacks[1]).props.children)
      .find(node => node.type === TransitionFeedback)
    const controls = React.Children.toArray(TransitionFeedback(warning.props).props.children)
      .flatMap(node => node.type === React.Fragment ? React.Children.toArray(node.props.children) : node)
    await controls.find(node => node.props.children === 'Send anyway').props.onClick()
    const ask = { prerequisite_ticket: 'COURSE-2', source_event: 8, note: 'Break the cycle by moving COURSE-2 first?' }
    assert.deepEqual(sent, [
      { path: '/tasks/COURSE-7/transition', method: 'POST',
        body: { transition: 'wait', blocked_by: 'COURSE-2', note: 'Check output.' } },
      { path: '/tasks/COURSE-7/wait-cycle-escalation', method: 'POST', body: ask },
      { path: '/tasks/COURSE-7/wait-cycle-escalation', method: 'POST', body: { ...ask, force_delivery: true } },
    ])
    assert.equal(changed, 1)
  } finally {
    delete fixture.directContext
    delete fixture.onSetState
    delete fixture.request
  }
})

test('ticket status controls submit the chosen transition and require an unblock condition and target when waiting', async () => {
  const props = { task: { id: 7, key: 'COURSE-7' }, actions: ['wait', 'update'], onChanged() {} }
  const sent = []
  const event = { preventDefault() {} }
  fixture.request = async (path, options) => { sent.push({ path, ...options }) }
  function form(action, note, waitKind, target, recheck = '', reason = '') {
    fixture.state = [action, note, waitKind, target, recheck, reason, false, null, '', null, false]
    return directForm(TaskTransition(props))
  }
  try {
    fixture.state = ['wait']
    const waiting = renderToStaticMarkup(React.createElement(TaskTransition, props))
    assert.match(waiting, /<option value="wait" selected="">Record a wait<\/option>/)
    assert.match(waiting, /Unblock condition/)
    assert.doesNotMatch(waiting, /Start work|Complete ticket|Return to Ready|Verified agent/)
    assert.match(waiting, /Link or create a blocking ticket for work someone owes/)
    assert.match(waiting, /Use a question for a human decision/)
    fixture.directContext = { timeZone: 'America/Los_Angeles' }
    await form('wait', '  ', 'ticket', 'COURSE-2').props.onSubmit(event)
    await form('wait', 'Confirm the export.', 'ticket', '  ').props.onSubmit(event)
    await form('wait', ' Check the export. ', 'external', 'nightly export').props.onSubmit(event)
    assert.equal(sent.length, 0)

    await form('update', ' Check the sample. ', 'ticket', '').props.onSubmit(event)
    await form('wait', ' Confirm the export. ', 'ticket', ' COURSE-2 ').props.onSubmit(event)
    await form('wait', ' Wait for the nightly check. ', 'external', ' nightly export ',
      '2030-04-01T12:00', 'The export runs outside the board.').props.onSubmit(event)
    assert.deepEqual(sent, [
      { path: '/tasks/COURSE-7/transition', method: 'POST', body: { transition: 'update', note: 'Check the sample.' } },
      { path: '/tasks/COURSE-7/transition', method: 'POST', body: { transition: 'wait', note: 'Confirm the export.', blocked_by: 'COURSE-2' } },
      { path: '/tasks/COURSE-7/transition', method: 'POST', body: {
        transition: 'wait', note: 'Wait for the nightly check.', on: 'nightly export',
        force: true, force_reason: 'The export runs outside the board.',
        recheck_local: '2030-04-01T12:00', recheck_time_zone: 'America/Los_Angeles',
      } },
    ])
  } finally {
    delete fixture.request
    delete fixture.directContext
  }
})

test('a Wait draft binds its action to the blocker event the editor saw', async () => {
  const path = '/tasks/COURSE-2'
  const task = { key: 'COURSE-7', wait_prompt: 'Check the specific dependency.' }
  const props = { task, actions: ['wait'], onChanged() {} }
  const sent = []
  fixture.request = async (url, options) => sent.push({ url, ...options })
  fixture.resources[path] = { data: { task: { key: 'COURSE-2', event_id: 42, title: 'Signature', note: 'Signing.' } } }
  function draft(eventId) {
    fixture.state = ['wait', 'Needs a signature.', 'ticket', 'COURSE-2', '', '', false, null, '', null, false,
      { eventId, action: 'Package the installer' }]
  }
  try {
    draft(42)
    const html = renderToStaticMarkup(React.createElement(TaskTransition, props))
    assert.match(html, /Check the specific dependency/)
    assert.match(html, /Signature/)
    fixture.directContext = { timeZone: 'America/Los_Angeles' }
    for (const eventId of [41, 42]) {
      draft(eventId)
      await directForm(TaskTransition(props)).props.onSubmit({ preventDefault() {} })
    }
    assert.deepEqual(sent.map(item => item.body), [{
      transition: 'wait', note: 'Needs a signature.', blocked_by: 'COURSE-2',
      blocker_event: 42, blocked_action: 'Package the installer',
    }])
  } finally {
    delete fixture.resources[path]
    delete fixture.request
    delete fixture.directContext
  }
})

test('recording a Decision sends the choice, rationale and next change to ticket Activity', async () => {
  const props = { task: { id: 7, key: 'COURSE-7' }, decision: true, onChanged() {} }
  const sent = []
  fixture.request = async (path, options) => sent.push({ path, ...options })
  try {
    const markup = renderToStaticMarkup(React.createElement(TaskActivityUpdate, props))
    assert.match(markup, /Record Decision/)
    assert.match(markup, /Rationale and what changes next/)
    fixture.directIds = ['decision']
    fixture.state = [' Use CSV. ', ' Consumers need a flat format. Update the export. ', ' https://example.test/evidence ']
    const form = directForm(TaskActivityUpdate(props))
    await form.props.onSubmit({ preventDefault() {} })
    assert.deepEqual(sent, [{ path: '/tasks/COURSE-7/activity/decision', method: 'POST',
      body: { note: 'Use CSV.', details: 'Consumers need a flat format. Update the export.',
        url: 'https://example.test/evidence' },
    }])
  } finally {
    delete fixture.directIds
    delete fixture.request
  }
})

test('confirming a blocker retains the exact waiting event and offers no override for an access denial', async () => {
  const props = { task: { id: 7, key: 'COURSE-7', event_id: 41 }, confirmBlocker: true, onChanged() {} }
  const sent = []
  const updates = []
  fixture.request = async (path, options) => {
    sent.push({ path, ...options })
    throw Object.assign(new Error('Project write access is required.'), { status: 403 })
  }
  fixture.onSetState = value => updates.push(value)
  try {
    fixture.directIds = ['evidence']
    fixture.state = [' Export verified. ', '', ' https://example.test/check ']
    const form = directForm(TaskActivityUpdate(props))
    await form.props.onSubmit({ preventDefault() {} })
    assert.deepEqual(sent, [{ path: '/tasks/COURSE-7/confirm-blocker', method: 'POST',
      body: { note: 'Export verified.', wait_event: 41, url: 'https://example.test/check' },
    }])
    fixture.state = [' Export verified. ', '', ' https://example.test/check ', false, updates[2]]
    const denied = renderToStaticMarkup(React.createElement(TaskActivityUpdate, props))
    assert.match(denied, /role="alert">Project write access is required\./)
    assert.doesNotMatch(denied, /Apply override/)
  } finally {
    delete fixture.directIds
    delete fixture.request
    delete fixture.onSetState
  }
})

test('a legacy Needs me link opens the scoped Inbox Questions filter', () => {
  const at = '2026-11-26T17:00:00Z'
  const task = { id: 7, key: 'COURSE-7', event_id: 41, decision_request_id: 41, waiting_on: 'sam',
    title: 'Choose a format', note: 'Which format should we use?', context: { choices: ['CSV'] }, links: [] }
  fixture.resources = {}
  fixture.state = ['verbose']
  fixture.pages = { '/notifications/inbox': filters => {
    if (filters.state === 'history') return { data: { items: [] } }
    assert.deepEqual(filters, { agent_options: 'true', project: 'COURSE', type: 'question', state: 'active', view: 'unified', track_deadline: 'true' })
    return { data: { items: [{ key: 'decision:41', id: 41, kind: 'decision', type: 'question', state: 'open', at, item: task }] } }
  } }
  const props = { session: { data: { actor: { kind: 'human', id: 'sam' } } }, project: 'COURSE',
    fragment: 'notifications-needs-me?project=COURSE' }
  const open = renderToStaticMarkup(React.createElement(Notifications, { ...props, verified: true }))
  assert.match(open, /<h1 id="notifications">Inbox<\/h1>/)
  assert.match(open, /value="question" selected="">Questions/)
  assert.match(open, /Which format should we use\?/)
  assert.match(open, /Answer options · CSV · Other/)
  assert.match(open, /href="#task-COURSE-7\?decision-scope=COURSE&amp;decision-request=41&amp;inbox-at=2026-11-26T17%3A00%3A00Z&amp;inbox-type=question">(?:(?!<\/a>).)*<span>Answer<\/span><\/a>/)
  const reader = renderToStaticMarkup(React.createElement(Notifications, { ...props, verified: false }))
  assert.doesNotMatch(reader, /Which format should we use\?|Answer options|Mark read/)
})

test('a lost decision response checks the same request and unlocks a retry only while open', async () => {
  const task = { id: 7, key: 'COURSE-7', event_id: 41, state: 'human_review',
    waiting_on: 'sam', context: { choices: ['CSV', 'JSON'] }, decision_request_id: 41 }
  const session = { data: { actor: { kind: 'human', id: 'sam' } } }
  const changedTask = { ...task, event_id: 43, state: 'ready', waiting_on: null, decision_request_id: null }
  const newRequest = { ...task, event_id: 44, decision_request_id: 44 }
  const event = { preventDefault() {} }

  for (const scenario of ['open', 'open-other', 'answered', 'closed', 'superseded-after-open']) {
    const other = scenario === 'open-other'
    const draft = { id: 41, choice: other ? '' : 'CSV', other, note: 'My answer', details: 'My draft details' }
    const status = ['open-other', 'superseded-after-open'].includes(scenario) ? 'open' : scenario
    const sent = []
    const updates = []
    const effects = []
    let completeRead
    let changes = 0
    let attempts = 0
    const post = { current: null }
    const lastRequest = { current: undefined }
    fixture.captureEffect = effect => effects.push(effect)
    fixture.onSetState = update => updates.push(update)
    fixture.request = async (path, options) => {
      sent.push({ path, ...options })
      if (!options.body) return new Promise(resolve => { completeRead = resolve })
      if (sent.length === 1) throw Object.assign(new Error('Bad Gateway'), { status: 502 })
      return { receipt: 'Decision recorded' }
    }

    function render(record, attempt = null, currentDraft = draft, currentSession = session) {
      effects.length = 0
      fixture.state = [currentDraft, attempt]
      fixture.refs = [post, { current: null }, lastRequest]
      fixture.directContext = {}
      try {
        const tree = DecisionForm({ task: record, session: currentSession, onChanged: () => { changes += 1 },
          onAnswerStarted: () => { attempts += 1 } })
        effects[0]()
        effects[1]()
        return tree
      } finally {
        delete fixture.directContext
      }
    }

    try {
      const original = directForm(render(task))
      await original.props.onSubmit(event)
      const checking = updates.at(-1)
      assert.equal(checking.status, 'checking')
      await original.props.onSubmit(event)
      assert.equal(sent.length, 1)
      assert.equal(attempts, 1)
      const pending = render(status === 'open' ? task : changedTask, checking)
      const waiting = renderToStaticMarkup(pending)
      assert.match(waiting, /Checking whether your answer was recorded/)
      assert.match(waiting, /<button class="acknowledgment-action acknowledgment-reply" type="submit" form="decision-form-41" aria-disabled="true" aria-busy="true">.*<span>Reply<\/span><\/button>/)
      assert.match(waiting, />My answer<\/textarea>/)
      assert.match(waiting, /My draft details/)
      assert.doesNotMatch(waiting, /Retry recording/)

      const missingTaskTree = render(undefined, checking)
      const checkReceipt = effects.at(-1)
      const missingTask = renderToStaticMarkup(missingTaskTree)
      assert.match(missingTask, /Checking whether your answer was recorded/)
      assert.match(missingTask, />My answer<\/textarea>/)
      const stop = checkReceipt()
      assert.equal(sent[1].path, '/tasks/COURSE-7/decision/41')
      assert.equal(sent[1].cache, 'no-store')
      assert.equal(sent[1].body, undefined)
      completeRead({ status, answer: status === 'answered' ? {
        event_id: 42, at: '2026-11-21T07:59:00Z', note: 'The recorded answer', choice: 'JSON',
      } : null })
      await new Promise(setImmediate)
      stop()
      assert.equal(sent.length, 2)
      const recovered = updates.findLast(update => update?.status === status)
      assert.ok(recovered)
      assert.equal(changes, status === 'open' ? 0 : 1)
      const view = render(status === 'open' ? task : changedTask, recovered, status === 'answered' ? null : draft)
      const result = renderToStaticMarkup(view)
      if (scenario === 'superseded-after-open') {
        assert.match(result, /Retry recording/)
        const superseded = render(newRequest, recovered)
        const checkSupersededReceipt = effects.at(-1)
        const verifying = renderToStaticMarkup(superseded)
        assert.match(verifying, /Checking whether your answer was recorded/)
        assert.match(verifying, />My answer<\/textarea>/)
        assert.doesNotMatch(verifying, /Retry recording/)
        await directForm(view).props.onSubmit(event)
        assert.equal(sent.length, 2)
        const stopSuperseded = checkSupersededReceipt()
        assert.equal(sent[2].path, '/tasks/COURSE-7/decision/41')
        completeRead({ status: 'closed', answer: null })
        await new Promise(setImmediate)
        stopSuperseded()
        const closed = updates.findLast(update => update?.status === 'closed')
        const newMarkup = renderToStaticMarkup(render(newRequest, closed))
        assert.match(newMarkup, /closed elsewhere/)
        assert.match(newMarkup, /My draft details/)
        assert.match(newMarkup, /<textarea rows="4" aria-describedby="decision-answer-format-44"><\/textarea>/)
        assert.doesNotMatch(newMarkup, /Retry recording/)
        assert.equal(changes, 1)
      } else if (status === 'open') {
        assert.match(result, /<button class="acknowledgment-action acknowledgment-reply" type="submit" form="decision-form-41">.*<span>Retry recording<\/span><\/button>/)
        await directForm(view).props.onSubmit(event)
        assert.deepEqual(sent[2].body, sent[0].body)
        assert.deepEqual(sent[2].body, { request_id: 41, note: 'My answer', details: 'My draft details',
          ...(other ? { other: true } : { choice: 'CSV' }) })
        assert.equal(attempts, 2)
        assert.equal(changes, 1)
      } else {
        assert.equal(directForm(view), undefined)
        if (status === 'answered') {
          assert.match(result, /href="#event-42-log">View your answer<\/a>/)
          assert.match(result, /The recorded answer/)
          assert.doesNotMatch(result, /My answer/)
        } else {
          assert.match(result, /closed elsewhere/)
          assert.match(result, /My draft details/)
        }
      }
      const otherViewer = renderToStaticMarkup(render(changedTask, recovered, draft, { data: { actor: { kind: 'human', id: 'other' } } }))
      assert.doesNotMatch(otherViewer, /View your answer|My draft|Retry recording|closed elsewhere/)
    } finally {
      delete fixture.refs
      delete fixture.captureEffect
      delete fixture.onSetState
      delete fixture.request
      fixture.state = []
    }
  }
})

test('My activity retains source metadata and links watched Goal outcomes', () => {
  const historical = { ...selected, action: 'source-event', label: 'Source update',
    context: { source_kind: 'local-file', provider_at: selected.at } }
  const other = { ...historical, id: 19, context: { source_kind: 'other-provider', provider_at: selected.at } }
  const goal = { ...selected, id: 20, goal_outcome_href: '#task-T-8?view=goal&project=T&goal-event=20' }
  fixture.resources = {}
  fixture.pages = { '/my-activity': { data: { items: [historical, other, goal], source_errors: [] } } }
  fixture.state = []
  const markup = renderToStaticMarkup(React.createElement(MyActivity, { revision: 0 }))
  assert.match(markup, /<span>Local file<\/span>/)
  assert.equal((markup.match(/Changed <span class="relative-time">/g) || []).length, 2)
  assert.match(markup, /href="#task-T-8\?view=goal&amp;project=T&amp;goal-event=20">View Goal outcome<\/a>/)
  assert.equal(markup.match(/>View Goal outcome<\/a>/g)?.length, 1)
  assert.doesNotMatch(markup, /other-provider/)
})

test('Notifications distinguishes a failed session lookup from sign-in or access requirements', () => {
  const render = session => renderToStaticMarkup(React.createElement(Notifications, { session, verified: false }))
  const failed = render({ error: { message: 'Request failed.', status: 503 }, retry: () => {} })
  assert.match(failed, /Unable to load your session\. Request failed\./)
  assert.match(failed, /<button type="button">Retry<\/button>/)
  assert.doesNotMatch(failed, /verified Raft account|Sign in with Raft/)
  assert.match(render({ error: { status: 401 } }), /Sign in with Raft to view your inbox/)
  assert.match(render({ data: { sign_in_available: true } }), /Sign in with Raft to view your inbox/)
  assert.match(render({ data: { sign_in_available: false } }), /Inbox requires a verified Raft account/)
})

test('readiness prompts link parked tickets, their dependencies, and the exact evidence events', () => {
  const tickets = [
    ['merged', 'Merge recorded'],
    ['deferred', 'Deferral recorded'],
    ['completed', 'Completion recorded'],
  ].map(([event_kind, label], index) => ({
    item: {
      id: index + 4, key: `COURSE-${index + 1}`, title: 'Check the release',
      criteria: 'Verify the reviewed build before resuming.',
      source_id: 2, source_key: 'T-2', source_title: 'Prepare the reviewed build',
      event_id: index + 10, event_kind,
    },
    label,
  }))
  fixture.state = []
  fixture.resources = { '/notifications/preferences': { data: { task_creations: false } } }
  fixture.pages = {
    '/notifications/inbox': ({ view }) => ({
      data: { items: view === 'updates' ? tickets.map(({ item }) => ({ kind: 'readiness', id: item.id, item })) : [] },
    }),
  }
  const session = { data: { actor: { kind: 'agent', id: 'Avery' } } }
  const markup = renderToStaticMarkup(React.createElement(Notifications, { session, verified: true }))
  assert.match(markup, /href="#task-COURSE-1".*Check the release/)
  assert.match(markup, /Check whether this task can move to Ready\./)
  assert.match(markup, /Verify the reviewed build before resuming\./)
  assert.match(markup, /href="#task-2".*Prepare the reviewed build/)
  for (const { item, label } of tickets) {
    assert.ok(markup.includes(`href="#event-${item.event_id}-log">${label}</a>`))
  }
  assert.doesNotMatch(markup, /Mark handled/)
})

function renderReminders(page) {
  fixture.pages = { '/notifications/task-reminders': page }
  fixture.resources = {}
  fixture.state = []
  return renderToStaticMarkup(React.createElement(Notifications, { session: {}, verified: true }))
}

test('reminder continuation keeps existing rows and disappears after the last page', () => {
  const task = { id: 1, title: 'Revisit the saved export', state: 'parked', dri: 'Avery' }
  const first = renderReminders({ data: { items: [task], next_cursor: 3 }, loadMore: () => {} })
  assert.match(first, /Revisit the saved export/)
  assert.match(first, /aria-label="Load more task reminders"[^>]*>Load more<\/button>/)

  const later = { ...task, id: 2, title: 'Check the source links' }
  const complete = renderReminders({ data: { items: [task, later], next_cursor: null } })
  assert.match(complete, /Revisit the saved export/)
  assert.match(complete, /Check the source links/)
  assert.doesNotMatch(complete, /aria-label="Load more task reminders"/)
})

test('loading and failed reminder requests remain visible while an empty first page stays quiet', () => {
  const loading = renderReminders({ pending: true })
  assert.match(loading, /Loading task reminders/)
  assert.doesNotMatch(loading, /id="reminders-title"/)
  assert.doesNotMatch(renderReminders({ data: { items: [] }, pending: true }), /id="reminders-title"|Loading task reminders/)
  const settled = { data: { items: [{ id: 1, title: 'Keep the saved reminder', state: 'parked' }] }, pending: true }
  assert.match(renderReminders(settled), /Keep the saved reminder/)
  const failed = renderReminders({ error: new Error('Fixture request failed.'), retry: () => {} })
  assert.match(failed, /Unable to load task reminders\. Fixture request failed\./)
  assert.match(failed, /<button type="button">Retry<\/button>/)
  assert.doesNotMatch(renderReminders({ data: { items: [] } }), /id="reminders-title"/)
})

const relationshipActions = /Add relationship|Edit relationship|Remove relationship|Create follow-up|Remove link|Save relationship/

test('open Goal relationships stay read-only even when the API allows changes', () => {
  const goal = {
    goal_id: 'G-1', ticket: 'T-7', project: 'T', title: 'Read a Goal', state: 'open', can_add_relationships: true,
    relationships: [{ id: 5, direction: 'outgoing', kind: 'related_to', can_edit: true,
      target: { key: 'T-6', title: 'Published sample', record_kind: 'ticket', url: '#task-T-6' } }],
  }
  fixture.resources = { '/tasks/T-7/goal': { data: { goal } } }
  try {
    for (const signedIn of [true, false]) {
      fixture.state = []
      const detail = renderToStaticMarkup(React.createElement(Goals, { ticket: goal.ticket, project: 'T', signedIn }))
      assert.match(detail, /Open graph.*Related to.*href="#task-T-6".*Published sample/)
      assert.doesNotMatch(detail, relationshipActions)
    }
  } finally {
    fixture.resources = {}
  }
})

test('Goal contributions appear once with either projection-only or paired responses', () => {
  const task = { id: 1, key: 'T-1', title: 'Contributor', state: 'ready' }
  const goal = { goal_id: 'G-2', ticket: 'T-2', project: 'T', title: 'Outcome', state: 'open',
    linked_work: [{ ticket: task.key, title: task.title }] }
  const record = { task, checklist: [], sources: [], workers: [],
    linked_goals: [{ ticket: goal.ticket, goal_id: goal.goal_id, title: goal.title, project: 'T' }] }
  fixture.resources = { '/tasks/T-1': { data: record }, '/tasks/T-2/goal': { data: { goal } } }
  fixture.pages = {}
  try {
    for (const paired of [false, true]) {
      if (paired) {
        const edge = { id: 3, kind: 'contributes_to', can_edit: false }
        record.relationships = [{ ...edge, direction: 'outgoing',
          target: { key: goal.ticket, title: goal.title, record_kind: 'goal', url: '#task-T-2?view=goal' } }]
        goal.relationships = [{ ...edge, direction: 'incoming',
          target: { ...task, record_kind: 'ticket', url: '#task-T-1' } }]
      }
      for (const [view, props, label] of [
        [Goals, { ticket: goal.ticket, project: 'T', signedIn: true }, 'Linked work'],
        [TaskDetail, { id: task.key, session: { data: { actor: { kind: 'agent' } } } }, 'Contributes to'],
      ]) {
        fixture.state = []
        const html = renderToStaticMarkup(React.createElement(view, props))
        assert.equal(html.split('>' + label + '<').length, 2)
        assert.doesNotMatch(html, relationshipActions)
      }
    }
  } finally {
    fixture.resources = {}
  }
})

test('ticket relationships keep origin, hierarchy, dependency, waits and peer requests distinct', () => {
  const task = { id: 7, key: 'T-7', title: 'Current ticket', state: 'waiting' }
  const target = { id: 8, key: 'T-8', title: 'Source', record_kind: 'ticket', url: '#task-T-8' }
  const record = { task, checklist: [], sources: [], workers: [], can_add_relationships: true,
    can_create_follow_up: true, peer_relationships: [{ kind: 'peer_request', direction: 'outgoing', target }] }
  fixture.resources = {
    '/tasks/T-7': { data: record },
    '/tasks/T-7/dependency-edges': { data: { items: [{ source: task, target }] } },
  }
  fixture.pages = {}
  const render = (kind = 'agent', detailContext = '') => {
    fixture.state = []
    return renderToStaticMarkup(React.createElement(TaskDetail, {
      id: task.key, session: { data: { actor: { kind } } }, detailContext,
    }))
  }
  try {
    for (const [kind, forward, inverse] of [
      ['originated_from', 'Originated from', 'Follow-ups'], ['part_of', 'Part of', 'Contains'],
      ['depends_on', 'Depends on', 'Required by'], ['supported_by', 'Supported by', 'Supports'],
      ['related_to', 'Related to', 'Related to'],
    ]) {
      record.relationships = [{ id: 1, kind, direction: 'outgoing', target, can_edit: true }]
      const detail = render()
      assert.match(detail, /Blocked by.*Source/)
      assert.match(detail, /Peer request for.*Source/)
      assert.ok(detail.includes('>' + forward + '<'))
      for (const viewer of ['human', 'agent', 'portal']) {
        const markup = render(viewer)
        assert.match(markup, /Open graph.*href="#task-T-8"/)
        assert.equal((markup.match(/class="record-relationship-link"/g) || []).length, 1)
        assert.doesNotMatch(markup, relationshipActions)
      }
      record.relationships[0].direction = 'incoming'
      assert.ok(render('agent', 'graph=true').includes('>' + inverse + '<'))
      assert.doesNotMatch(render(), /Edit relationship with/)
    }
    record.can_add_relationships = false
    assert.doesNotMatch(render(), relationshipActions)
  } finally {
    fixture.resources = {}
    fixture.pages = {}
    fixture.state = []
  }
})

test('Self-diagnostics restricts destinations and reads investigators from the chosen project', () => {
  const projects = [{ prefix: 'T', title: 'Taskboard', can_manage_lifecycle: true },
    { prefix: 'OPS', title: 'Operations', can_manage_lifecycle: true }, { prefix: 'R', title: 'Read only' }]
  const config = { can_edit: true, enabled: true, destination_project: 'OPS', investigator: 'a',
    agent_scope: 'selected', selected_agents: ['b'], daily_limit: 3, open_limit: 1, ready_minutes: 10, in_progress_minutes: 30 }
  const render = () => renderToStaticMarkup(React.createElement(DiagnosticsSettings, { project: 'T', projects }))
  fixture.resources = {
    '/projects/T/self-diagnostics': { data: config },
    '/reports/agent-inbox?project=T': { data: { agents: [{ id: 'b', name: 'Blake' }] } },
    '/reports/agent-inbox?project=OPS': { data: { agents: [{ id: 'a', name: 'Avery' }] } },
  }
  try {
    const html = render()
    assert.match(html, /role="switch".*checked/)
    assert.match(html, /Selected agents only.*Human and watcher-only.*Agents in T.*Search agents.*1 selected.*checked.*Blake/)
    config.selected_agents = []
    assert.match(render(), /Nobody will be monitored/)
    config.agent_scope = 'all'
    assert.doesNotMatch(render(), /Agents in T|Blake/)
    assert.match(html, /Destination project.*selected="">Operations.*Investigator.*selected="">Avery/)
    assert.doesNotMatch(html.split('Destination project')[1], /Read only/)
    assert.match(html, /max="100".*max="1440"/)
    assert.match(html, /role="switch"\/>Return stalled investigations/)
    config.resume_investigations = true
    assert.match(render(), /role="switch" checked=""\/>Return stalled investigations/)
    config.can_edit = false
    assert.doesNotMatch(render(), /Investigator|Avery|Save self-diagnostics|Return stalled investigations/)
  } finally {
    fixture.resources = {}
  }
})

test('agent avatars keep a rounded square for pictures and initials, leaving other identities round', () => {
  for (const large of [true, false]) {
    const html = renderToStaticMarkup(React.createElement(AssigneeAvatar, { name: 'Avery', kind: 'agent', url: '/photo', large }))
    assert.match(html, large ? /width="35" height="35"/ : /width="19" height="19"/)
  }
  for (const kind of ['agent', 'human', undefined]) {
    for (const url of ['https://example.test/photo.png', null]) {
      const html = renderToStaticMarkup(React.createElement(AssigneeAvatar, { name: 'Avery Hill', kind, url }))
      assert.equal(html.includes('agent-avatar'), kind === 'agent')
      assert.match(html, url ? /<img .*alt=""/ : /aria-hidden="true">AH/)
    }
  }
})

test('Progress pairs scoped completions with next steps and omits viewer asks', () => {
  const action = { ticket: 'T-90', title: 'Review change', owner: 'Avery', step: 'Check the diff',
    reason: 'Urgent', order_unset: true, releases: ['T-43'], release_count: 2 }
  const next = { ...action, ticket: 'T-2', title: 'Prepare release' }
  const data = {
    observed_at: '2026-12-12T21:05:00Z', partial: true,
    decisions: [{ ...action, ask_id: 3, question: 'Ship now?' }],
    questions: [{ ...next, ask_id: 4, question: 'Any suggestions?' }],
    actions: [action, next], owners: [{ owner: 'Avery', now: action, next }],
    timed: [{ ...action, return_at: '2026-12-13T10:00:00Z' }, { ...next, return_at: '2026-12-15' }],
    conditional: [{ ...next, waiting_for: ['T-55'] }],
  }
  const path = queryPath('/team-briefing', { project: 'T' })
  const all = queryPath('/team-briefing', { scope: 'all' })
  fixture.resources[path] = { data }
  fixture.resources[all] = { data: { observed_at: data.observed_at, partial: false,
    decisions: [], questions: [], actions: [], owners: [], timed: [], conditional: [] } }
  try {
    const html = renderToStaticMarkup(React.createElement(TeamBriefing, { project: 'T' }))
    assert.match(html, /Partial coverage.*No linked completions.*See completed tasks/)
    assert.doesNotMatch(html, /Ship now|Any suggestions|Needs you/)
    data.handoffs = [{ ...next, rank: 1, goal_ticket: 'T-10', goal_title: 'Release', tied: true,
      stage: 'review', next_step: 'Verify the build',
      completed: { ticket: 'T-1', title: 'Build candidate', event_id: 42, at: data.observed_at } }]
    data.needs_you = { status: 'available', items: [{ ...data.decisions[0], kind: 'decision' }] }
    const card = renderToStaticMarkup(React.createElement(TeamBriefing, { project: 'T' }))
    assert.match(card, /Rank 1.*Tied.*T-10.*view=goal.*Release.*Avery · Review.*T-2.*Verify the build.*Latest completion.*#event-42-log.*Build candidate/)
    assert.doesNotMatch(card, /Ship now|Needs you|Latest activity/)
    assert.match(card, /view=tasks&amp;state=done&amp;project=T/)
    const empty = renderToStaticMarkup(React.createElement(TeamBriefing))
    assert.match(empty, /No linked completions.*reports-all/)
    data.handoffs.push({ goal_ticket: 'T-99', goal_title: 'Unchanged goal' })
    data.handoffs.push({ ...next, goal_ticket: 'T-20', goal_title: 'Restore CPU headroom',
      ticket: 'T-4', stage: 'in_progress', next_step: 'Compare CPU before rollout' })
    Object.assign(data.handoffs[0], { ticket: 'T-90', next_step: 'Waiting on you', stage: 'waiting' })
    const waiting = renderToStaticMarkup(React.createElement(TeamBriefing, { project: 'T' }))
    assert.match(waiting, /Waiting for a decision.*Avery · Assigned to human.*decision-request=3.*Latest completion.*In progress.*Restore CPU headroom.*Compare CPU before rollout/)
    assert.doesNotMatch(waiting, /Unchanged goal|Your decision|Ship now/)
    data.urgent = [{ ticket: 'T-30', title: 'Unranked incident', stage: 'ready', owner: 'Blake' }]
    data.handoffs[0].completed = null
    fixture.resources['/goals?project=T'] = { data: { items: [
      { ticket: 'T-45', title: 'Unstaffed release', state: 'open', health_status: 'at_risk',
        owner: 'Avery', assessment: { next_action: 'Choose a reviewer' } },
    ] } }
    const grouped = renderToStaticMarkup(React.createElement(TeamBriefing, { project: 'T' }))
    assert.match(grouped, /At risk.*Unstaffed release.*Avery.*Choose a reviewer.*High priority.*Ready and In progress tasks only.*Unranked incident.*Waiting for a decision.*Restore CPU headroom/)
    assert.doesNotMatch(grouped, /Latest completion|stalled/)
    delete fixture.resources['/goals?project=T']
  } finally {
    delete fixture.resources[path]
    delete fixture.resources[all]
  }
})

test('Reports searches goals by title and ticket with at-risk results first and preserves filter links', () => {
  const items = ['on_track', 'at_risk'].map((health_status, i) => ({
    goal_id: 'G-' + i, ticket: 'T-' + (i + 1), title: i ? 'Fix export' : 'Publish guide', state: 'open', health_status,
  }))
  fixture.resources = { '/goals?project=T': { data: { items } } }
  const render = props => renderToStaticMarkup(React.createElement(Goals, { project: 'T', allLabel: true, ...props }))
  try {
    assert.match(render({}), /Goals by risk.*Fix export.*Publish guide/)
    assert.doesNotMatch(render({ query: 'T-1' }), /Fix export/)
    const filtered = render({ query: 'EXPORT', health: 'at_risk' })
    assert.match(filtered, /goal_q=EXPORT&amp;health=at_risk.*Fix export/)
    assert.doesNotMatch(filtered, /Publish guide/)
    assert.match(render({ query: 'missing' }), /No matching goals/)
  } finally {
    fixture.resources = {}
  }
})

test('Goals keeps the Agent filter on empty lists and every Reports entry path', () => {
  const items = ['Avery', 'Blake'].map((owner, i) => ({
    owner, owner_profile: i ? undefined : { name: owner, avatar_url: '/avatar/avery' },
    goal_id: 'G-' + i, title: 'Review ' + i, project: 'T', state: 'open',
  }))
  const render = props => renderToStaticMarkup(React.createElement(Goals, props))
  fixture.resources = {
    '/goals': { data: { items: [] } },
    '/goals?project=T': { data: { items }, pending: true },
    '/reports/goal-activity?project=T': { data: { items: [{ owner: 'Casey', key: 'T-3' }] } },
    '/reports/goal-activity?project=T&owner=Avery&watching=true&include_recent=true&limit=20': { data: { items: [] } },
  }
  try {
    for (const from of ['active', 'all', 'watching']) {
      const html = render({ project: 'T', from, agent: 'Avery', signedIn: true, status: 'stopped', sort: 'owner' })
      assert.match(html, /aria-label="Agent · Avery".*All agents.*aria-pressed="true".*src="\/avatar\/avery".*Avery.*aria-pressed="false".*Blake/)
      if (from !== 'watching') assert.match(html, /aria-pressed="false".*Casey/)
      assert.match(html, /No stopped goals/)
      assert.match(html, /Back to Reports/)
      assert.doesNotMatch(html, /class="goal-row-title"/)
    }
    const manual = render({ project: 'T', agent: 'Blake', from: 'watching', watchingOnly: false, sort: 'owner' })
    assert.match(manual, /view=watching.*Back to Reports/)
    assert.match(manual, /from=watching&amp;watching=false.*Review 1/)
    assert.doesNotMatch(manual, /Review 0/)
    assert.match(render({}), /aria-label="Agent · All agents"/)
    assert.match(render({ agent: 'missing' }), /aria-label="Agent · Selected agent"/)
    assert.doesNotMatch(render({ goalId: 'G-1' }), /aria-label="Agent · /)
  } finally {
    fixture.resources = {}
  }
})

test('Team briefing separates delivery evidence from work dependencies', () => {
  const path = queryPath('/team-briefing', { project: 'T' })
  const observed_at = '2026-12-12T21:00:00Z'
  const render = delivery => {
    fixture.resources[path] = { data: {
      observed_at, delivery, actions: [], decisions: [], questions: [], owners: [], timed: [],
      conditional: [{ ticket: 'T-2', waiting_for: ['T-1'], releases: [], release_count: 0 }],
    } }
    return renderToStaticMarkup(React.createElement(TeamBriefing, { project: 'T', mode: 'team' }))
  }
  try {
    assert.match(render(), /Delivery · Unknown/)
    for (const [status, label] of [['unknown', 'Unknown'], ['current', 'Current'], ['no_delivery_due', 'No delivery due']]) {
      const html = render({ status, observed_at, exceptions: [] })
      assert.ok(html.includes('Delivery · ' + label))
      assert.doesNotMatch(html, /<summary>Delivery/)
      assert.match(html, /Waiting for.*#task-T-1\?project=T/)
    }
    assert.match(render({ status: 'stopped' }), /Delivery stopped for affected recipients.*Lens.*Waiting for/)
    const exceptions = [
      { ticket: 'T-2', status: 'acceptance_unconfirmed', observed_at, event_id: 42, retry_at: '2026-12-12T21:05:00Z' },
      { ticket: 'T-3', status: 'accepted_awaiting_start', observed_at: null, event_id: null, retry_at: null },
    ]
    assert.match(render({ status: 'unknown', exceptions }), /Unknown · 2 exceptions.*Acceptance unconfirmed/)
    const html = render({ status: 'exceptions', observed_at, exceptions })
    assert.match(html, /Delivery · 2 exceptions/)
    assert.doesNotMatch(html, /<details|<summary/)
    assert.match(html, /Acceptance unconfirmed.*#task-T-2\?project=T.*#event-42-log.*Next retry.*21:05:00Z/)
    assert.match(html, /Accepted, awaiting start.*#task-T-3\?project=T/)
    assert.doesNotMatch(html, /event-null|Invalid Date|1970-/)
  } finally {
    delete fixture.resources[path]
  }
})

test('ticket Feedback precedes Asks and older answers stay visible with collapsible prompts', () => {
  const at = '2026-11-21T07:00:00Z'
  const ask = (id, fields) => ({ id, task_id: 1, sender: 'Avery', audience: 'team',
    reason: 'Review sample ' + id, raised_at: at, links: [], ...fields })
  const closed = { handled_at: at, answer: 'Looks good.', resolved_by: 'Sam', can_resolve: false }
  function render(ticket_asks) {
    fixture.state = []
    fixture.pages = { '/notifications/requests': { data: { items: [] } } }
    fixture.resources = { '/tasks/1': { data: {
      task: { id: 1, key: 'T-1', title: 'Review the chart', state: 'ready', dri: 'Avery' },
      feedback: { enabled: true, question: 'Any changes?' }, ticket_asks, checklist: [], sources: [], workers: [],
    } } }
    return renderToStaticMarkup(React.createElement(TaskDetail, {
      id: 1, session: { data: { actor: { id: 'Sam', kind: 'human' } } },
    }))
  }
  const mixed = render([ask(1), ask(4, closed), ask(2, closed), ask(3)])
  assert.match(mixed, /<h2[^>]*>Feedback.*Any changes.*<h2>Ask.*Review sample 4.*Looks good.*Review sample 3.*Original question and options.*Review sample 2.*<\/details>.*Looks good.*Review sample 1/)
  assert.doesNotMatch(mixed, /class="past-ask"/)
  const all = render([ask(1, closed), ask(2, { canceled_at: at }), ask(3, closed)])
  assert.equal(all.match(/<details class="past-ask">/g).length, 1)
  assert.match(all, /Review sample 3.*Looks good.*<summary>.*Canceled by sender/)
  assert.doesNotMatch(render([]), /<h2>Ask|past-ask/)
})

test('Needs you filters before counting and orders equal times by numeric ID without changing the preview', () => {
  const items = ['9', '11', '5', '7'].map((id, index) => ({
    id: 'request:' + id, ticket: 'T-' + id, title: 'Example ' + id, kind: 'request', intent: 'ask',
    requester: index === 3 ? 'Sam' : 'Avery', requester_profile: { kind: 'agent' },
    asked_at: '2026-12-12T10:00:00Z', effective_priority: index === 2 ? 'high' : 'normal',
  }))
  function render(agent, sort) {
    fixture.state = [null, { agent, sort, limit: 10 }, true]
    return renderToStaticMarkup(React.createElement(ReportRequests, { page: { data: { items } }, project: 'T', previewLimit: 1 }))
  }
  const ranked = render('Avery', 'priority')
  assert.match(ranked, /Needs you · 3.*Agent · Avery.*Sort · Priority.*Example 5.*Example 11.*Example 9/)
  assert.doesNotMatch(ranked, /Example 7/)
  assert.match(render('Avery', 'oldest'), /Example 5.*Example 9.*Example 11/)
  assert.match(render('Avery', 'newest'), /Example 11.*Example 9.*Example 5/)
  assert.match(render('', ''), /Needs you · 4.*Example 9.*Example 11.*Example 5.*Example 7/)
})

test('Inbox requests the same sender and order for active and unseen History pages', () => {
  const seen = []
  fixture.pages = { '/notifications/inbox': filters => {
    seen.push(filters)
    const agent_options = filters.state === 'history' ? [{ key: 'a', profile: { name: 'Avery', kind: 'agent' } }] : []
    return { data: { items: [], agent_options } }
  } }
  try {
    const html = renderToStaticMarkup(React.createElement(Notifications, {
      session: { data: { actor: { kind: 'human', id: 'sam' } } }, verified: true, project: 'T',
      fragment: 'inbox?project=T&agent=a&sort=oldest&type=fyi',
    }))
    assert.deepEqual(seen.map(row => row.state), ['active', 'history'])
    for (const row of seen) assert.deepEqual([row.project, row.type, row.agent, row.sort, row.agent_options],
      ['T', 'fyi', 'a', 'oldest', 'true'])
    assert.match(html, /Agent · Avery.*Sort · Oldest asked/)
  } finally {
    fixture.pages = {}
  }
})

test('Next uses chronological or priority cursors with the selected sender', () => {
  const after = { kind: 'request', id: 17 }
  const at = '2026-12-15T23:00:00Z'
  for (const sort of ['', 'priority', 'newest', 'oldest']) {
    const pass = { at, sort, priority: 'low', agent: 'Avery' }
    const params = new URL(actionableInboxPath('T', { after, pass }), 'https://example.test').searchParams
    assert.equal(params.get('agent'), 'Avery')
    assert.equal(params.get('sort'), sort || null)
    const position = [at, after.kind, after.id]
    if (!sort || sort === 'priority') position.push('low')
    assert.deepEqual(JSON.parse(params.get('before')), position)
  }
})

test('direct reports stay selected in Tasks, Kanban and Inbox Next without an individual key', () => {
  const group = 'reports:sam'
  const calls = []
  fixture.resources = { '/reporting-lines?project=T': { data: { items: [
    { project: 'T', key: 'sam', profile: { name: 'Sam' }, kind: 'human' },
    { project: 'T', key: 'blake', kind: 'team_dri', reports_to: 'sam' },
  ] } } }
  fixture.pages = { '/tasks': filters => {
    calls.push(queryPath('/tasks', filters))
    return { data: { items: [] } }
  } }
  try {
    for (const layout of ['list', 'kanban']) {
      fixture.state = [{}, false]
      const markup = renderToStaticMarkup(React.createElement(WorkQueue, {
        layout, filters: { state: 'ready', dri_group: group }, project: 'T', listStates: ['ready'],
      }))
      assert.match(markup, /value="group:reports:sam" selected="">Reports to Sam/)
      assert.equal(calls.length, 1)
      const params = new URLSearchParams(calls.pop().split('?')[1])
      assert.equal(params.get('dri_group'), group)
      assert.equal(params.has('dri'), false)
    }
    const next = actionableInboxPath('T', { pass: { agent: 'group:' + group } })
    const params = new URL(next, 'https://example.test').searchParams
    assert.equal(params.get('dri_group'), group)
    assert.equal(params.has('agent'), false)
  } finally {
    fixture.resources = {}
    fixture.pages = {}
    fixture.state = []
  }
})

test('grouped Goals wait for reporting lines before deciding list and detail availability', () => {
  const goal = { goal_id: 'G-42', ticket: 'T-42', project: 'T', owner: 'Avery', state: 'open', title: 'Review launch' }
  const directory = '/reporting-lines?project=T'
  fixture.state = []
  fixture.resources = {
    '/goals?project=T': { data: { items: [goal] } },
    '/tasks/T-42/goal': { data: goal },
  }
  const render = props => renderToStaticMarkup(React.createElement(Goals, {
    project: 'T', agent: 'group:reports:sam', ...props,
  }))
  try {
    for (const props of [{}, { ticket: 'T-42' }]) {
      fixture.resources[directory] = { pending: true }
      const loading = render(props)
      assert.match(loading, /Loading reporting lines/)
      assert.doesNotMatch(loading, /No open goals|goal is unavailable|No matches in the latest/)
      fixture.resources[directory] = { error: new Error('Service unavailable') }
      const failed = render(props)
      assert.match(failed, /Unable to load reporting lines.*Retry/)
      assert.doesNotMatch(failed, /No open goals|goal is unavailable|No matches in the latest/)
    }
    assert.match(render({ agent: 'Avery' }), /Review launch/)
    fixture.resources[directory] = { data: { items: [{ project: 'T', key: 'Avery', reports_to: 'sam' }] } }
    assert.match(render({}), /Review launch/)
  } finally {
    fixture.resources = {}
  }
})

test('compact Needs you matches the manager and direct reports by key across visible projects', () => {
  const manager = { project: 'T', key: 'sam', kind: 'human', profile: { name: 'Sam' } }
  const agent = { project: 'T', key: 'avery', kind: 'team_dri', reports_to: 'sam' }
  const lines = [manager, agent, { ...manager, key: 'other' }, { ...manager, project: 'LAB' },
    { ...agent, project: 'LAB' }]
  const items = [['T', 'sam'], ['T', 'avery'], ['T', 'other'], ['LAB', 'sam'], ['LAB', 'avery']]
    .map(([project, requester], i) => ({
      id: 'request:' + i, kind: 'request', title: project + ' from ' + requester,
      ticket: project + '-' + (i + 1), requester, asked_at: '2026-12-16T01:00:00Z',
    }))
  fixture.resources = { '/reporting-lines?scope=all': { data: { items: lines } } }
  fixture.state = [null, { agent: 'group:reports:sam', limit: 10 }, true]
  try {
    const markup = renderToStaticMarkup(React.createElement(ReportRequests, { page: { data: { items } } }))
    assert.match(markup, /Needs you · 4.*T from sam.*T from avery.*LAB from sam.*LAB from avery/)
    assert.doesNotMatch(markup, /T from other/)
  } finally {
    fixture.state = []
    fixture.resources = {}
  }
})

test('Needs you counts tagged requests independently on one ticket and keeps the choices on no match', () => {
  const items = [
    { id: 'decision:1', kind: 'decision', title: 'Read the proposal', tags: ['size:l'] },
    { id: 'request:2', kind: 'request', title: 'Quick check', intent: 'ask', tags: ['size:s', 'beta'] },
    { id: 'request:3', kind: 'request', title: 'Short update', intent: 'fyi', tags: ['size:s'] },
    { id: 'request:4', kind: 'request', title: 'No tag', intent: 'ask' },
  ].map(row => ({ ...row, ticket: 'T-8', requester: 'Avery', requester_profile: { kind: 'agent' },
    asked_at: '2026-12-16T01:00:00Z' }))
  const render = (tag, agent = 'Avery') => {
    fixture.state = [null, { agent, tag, sort: 'oldest', limit: 10 }, true]
    return renderToStaticMarkup(React.createElement(ReportRequests, { page: { data: { items } }, project: 'T', previewLimit: 10 }))
  }
  const tagged = render('size:s')
  assert.match(tagged, /Short update.*href="#inbox\?agent=Avery&amp;sort=oldest&amp;tag=size%3As&amp;project=T">View all in Inbox/)
  assert.match(tagged, /Needs you · 2.*Tag · size:s.*All tags.*Sort · Oldest asked/)
  assert.match(tagged, /inbox-tag=size%3As.*Quick check.*class="request-tag">size:s.*class="request-tag">beta.*Short update/)
  assert.doesNotMatch(tagged, /Read the proposal|No tag/)
  assert.match(render('size:l', 'Sam'), /Needs you · 0.*All tags.*size:s.*No matching requests/)
  assert.match(render(''), /Needs you · 4.*Read the proposal.*Quick check.*Short update.*No tag/)
})

test('Team preview asks for scoped tag choices and filters before the three-row limit', () => {
  const calls = []
  fixture.pages = { '/notifications/team-asks': (filters, options) => {
    calls.push([filters, options.limit])
    return { data: { items: [], tag_options: ['size:s', 'size:l'], actionable_count: 0 } }
  } }
  try {
    fixture.state = [{ agent: 'group:reports:Sam', tag: 'size:s', sort: 'oldest' }, {}, true]
    const html = renderToStaticMarkup(React.createElement(ReportRequests, { project: 'T', page: {}, teamAsks: true }))
    assert.deepEqual(calls, [[{ project: 'T', state: 'open', count: 'true', agent_options: 'true',
      dri_group: 'reports:Sam', tag: 'size:s', sort: 'oldest' }, 3]])
    assert.match(html, /Team asks · 0.*audience=team.*tag=size%3As.*Tag · size:s.*All tags.*size:l.*No matching Team asks/)
  } finally {
    fixture.pages = {}
  }
})

test('Inbox and Team keep tags in active and history pages and render only request tags', () => {
  for (const team of [false, true]) {
    const seen = []
    fixture.pages = { [team ? '/notifications/team-asks' : '/notifications/inbox']: filters => {
      seen.push(filters)
      const history = filters.state === 'history'
      return { data: { tag_options: history ? ['review'] : ['size:s'], items: [
        { id: 3, key: 'request:3', type: 'question', state: history ? 'history' : 'open', kind: 'request',
          at: '2026-12-16T01:00:00Z', effort: 'S', tags: ['size:s', 'beta'], audience: team ? 'team' : 'own',
          item: { task_key: 'T-1', task_title: 'Review preview', reason: 'Proceed?', tags: ['ticket-only'] } },
      ] } }
    } }
    try {
      const html = renderToStaticMarkup(React.createElement(Notifications, {
        session: { data: { actor: { kind: 'human', id: 'Sam' }, capabilities: { team_asks: true } } },
        verified: true, project: 'T', fragment: 'inbox?project=T&type=question&agent=Avery&tag=size%3As&sort=newest&audience=' + (team ? 'team' : 'own'),
      }))
      assert.deepEqual(seen.map(r => [r.state, r.tag, r.agent, r.sort]), [
        [team ? 'open' : 'active', 'size:s', 'Avery', 'newest'], ['history', 'size:s', 'Avery', 'newest'],
      ])
      assert.match(html, /Tag · size:s.*All tags.*review/)
      assert.equal(html.match(/class="request-tag">beta/g).length, 2)
      assert.doesNotMatch(html, /ticket-only/)
    } finally {
      fixture.pages = {}
    }
  }
})

test('request tags survive a ticket round trip and Next with group and sort intact', () => {
  const tag = 'R&D + beta'
  for (const type of ['question', 'fyi']) {
    const row = { type, kind: 'request', id: 72, at: '2026-12-16T01:00:00Z', item: { task_key: 'T-8' } }
    const pass = { questions: type === 'question', fyi: type === 'fyi', tag, agent: 'group:reports:Sam', sort: 'oldest' }
    const href = inboxItemHref(row, 'T', pass)
    const restored = readAskInboxPass(new URLSearchParams(href.split('?')[1]))
    const back = new URLSearchParams(askInboxReturnHref('T', restored).split('?')[1])
    const next = new URLSearchParams(actionableInboxPath('T', { after: row, pass: restored }).split('?')[1])
    for (const params of [back, next]) {
      assert.equal(params.get('tag'), tag)
      assert.equal(params.get('sort'), 'oldest')
      assert.equal(params.get('type'), type)
    }
    assert.equal(back.get('agent'), pass.agent)
    assert.equal(next.get('dri_group'), 'reports:Sam')
    assert.equal(next.has('before'), type === 'question')
    assert.equal(next.has('after_id'), type === 'fyi')
  }
})

test('Global reporting lines use one agent and one visible human manager across memberships', () => {
  const items = [
    { key: 'Avery', kind: 'local_dri', reports_to: null },
    { key: 'Blake', kind: 'team_dri' },
    { key: 'Sam', kind: 'human' },
  ].map(row => ({ ...row, project: 'T', profile: { name: row.key } }))
  items.push({ ...items[0], project: 'LAB', reports_to: null }, { ...items[2], project: 'LAB' })
  fixture.state = []
  fixture.pages = { '/reports': { data: { items: [] } } }
  const data = { items, editable: true, assignments: { Avery: 'Sam' } }
  fixture.resources = { '/reporting-lines?scope=all': { data } }
  assert.doesNotMatch(renderToStaticMarkup(React.createElement(Reports, { project: 'T' })), /Save reporting line/)
  const render = () => renderToStaticMarkup(React.createElement(ReportingLines))
  const html = render()
  assert.doesNotMatch(html, /Project<select/)
  assert.equal(html.match(/value="Avery"/g).length, 1)
  const manager = html.split('Reports to<select')[1].split('</select>')[0]
  assert.equal(manager.match(/value="Sam"/g).length, 1)
  assert.match(manager, /Unassigned.*selected.*Sam/)
  assert.doesNotMatch(manager, /Avery|Blake/)
  data.editable = false
  assert.doesNotMatch(render(), /Save reporting line/)
  data.upgrade_pending = true
  const paused = render()
  assert.match(paused, /Reports to<select disabled.*selected.*Sam/)
  assert.match(paused, /Manager edits are paused/)
  assert.doesNotMatch(paused, /Save reporting line|Project<select/)
})

test('Activity and wake modes request groups before pagination and keep the individual field clear', () => {
  for (const suffix of ['', '&action=wake', '&action=wake&wake_status=pending', '&action=wake&wake_status=goals', '&action=wake&wake_status=all']) {
    const fragment = 'activity?project=T&dri_group=reports:sam' + suffix
    fixture.state = []
    fixture.resources = { '/reporting-lines?project=T': { data: { items: [
      { key: 'sam', kind: 'human', project: 'T', profile: { name: 'Sam' } },
      { key: 'sam2', kind: 'human', project: 'T', profile: { name: 'Sam' } },
      { key: 'second', kind: 'team_dri', project: 'T', reports_to: 'sam2' },
      { key: 'lee', kind: 'human', project: 'T', profile: { name: 'Lee' } },
      { key: 'agent', kind: 'team_dri', project: 'T', reports_to: 'sam' },
    ] } } }
    fixture.pages = { '/activity': filters => {
      assert.equal(filters.dri_group, 'reports:sam')
      assert.equal(filters.actor, undefined)
      assert.equal(filters.project, 'T')
      return { data: { items: [] } }
    } }
    const markup = renderToStaticMarkup(React.createElement(WorkLog, { fragment, project: 'T' }))
    assert.match(markup, /value="Reports to Sam"/)
    assert.match(markup, /value="Reports to Sam 2"/)
    assert.doesNotMatch(markup, /Reports to Lee/)
    assert.match(markup, /Clear filters/)
  }
})

test('Needs you puts the ticket before each Ask, FYI and decision, respecting preview settings', () => {
  const items = [
    { kind: 'request', intent: 'ask', detail: 'Which <day>?\n\nAdditional details', title: 'Review **copy**' },
    { kind: 'request', intent: 'fyi', detail: 'FYI  \nbody', priority: 'high', urgency_level: 5, urgency_scale: 6 },
    { kind: 'decision', detail: 'Decision body' },
    { kind: 'request', intent: 'ask', detail: '  ' },
    { kind: 'request', intent: 'ask', detail: 'Same title', effort: 'S', tags: ['release', 'timing'] },
  ].map((item, i) => ({ id: item.kind + ':' + i, title: 'Same title', ticket: 'T-2', ...item }))
  const render = showAskPreview => {
    fixture.state = [null, {}, true]
    return renderToStaticMarkup(React.createElement(ReportRequests, {
      page: { data: { items } }, project: 'T', previewLimit: 10, showAskPreview,
    }))
  }
  assert.doesNotMatch(render(false), /Which|FYI body|Decision body/)
  const enabled = render(true)
  assert.match(enabled, /request-lines-title">Review <strong>copy<[/]strong>.*request-lines-detail">Which &lt;day&gt;[?]/)
  assert.equal(enabled.match(/request-lines-detail/g).length, 3)
  const fyi = enabled.match(/<li class="concise-request".*?<[/]li>/)[0]
  assert.match(fyi, /request-lines-title">Same title.*request-lines-detail">FYI body.*data-request-kind="fyi"/)
  assert.match(fyi, /Urgent · urgency 5 of 6/)
  assert.doesNotMatch(fyi, /ask-size|ask-date/)
  assert.match(enabled, /request-lines-detail">Decision body/)
  assert.match(enabled, /request-tag">release.*request-tag">timing/)
  assert.doesNotMatch(enabled, /Additional details/)
})

test('Question ticket starts queue and preview before detail and shares only the matching position', () => {
  const props = { project: 'T', revision: 1, after: { kind: 'request', id: 8 },
    pass: { at: '2026-12-29T12:00:00Z', tag: 'release' } }
  const path = actionableInboxPath('T', props)
  const previews = []
  const original = fixture.pages['/notifications/inbox']
  fixture.pages['/notifications/inbox'] = filters => {
    previews.push(filters)
    return {}
  }
  try {
    for (const id of [null, 8, 9]) {
      fixture.resourceReads = []
      const receipt = id && React.createElement(InboxReceiptActions, { ...props, after: { ...props.after, id } })
      renderToStaticMarkup(React.createElement(InboxPreviewEnabled.Provider, { value: true },
        React.createElement(QuestionInboxReads, props, receipt)))
      const reads = fixture.resourceReads.filter(Boolean)
      assert.deepEqual(reads, id === 9
        ? [path, actionableInboxPath('T', { ...props, after: { ...props.after, id } })] : [path])
    }
    assert.equal(previews.length, 3)
    assert.ok(previews.every(filters => filters.project === 'T' && filters.type === 'question' && filters.tag === 'release'))
  } finally {
    fixture.pages['/notifications/inbox'] = original
    delete fixture.resourceReads
  }
})
