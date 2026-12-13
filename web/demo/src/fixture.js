import { createTimeZoneFormatters } from '../../src/timeZone.js'
import workflow from './workflow.json' with { type: 'json' }

const repository = 'https://github.com/skyzh/taskboard'
const pull = repository + '/pull/1264'
const merge = '426ebf8ac260d0f39fac15c99dd2c968d9c9e6b2'
const project = { prefix: 'T', title: 'Taskboard' }
export const profiles = {
  loom: { avatar_url: new URL('./avatars/loom.svg', import.meta.url).href, id: 'loom', name: 'Loom', kind: 'agent', dri_kind: 'team', role: 'Backend' },
  caliper: { avatar_url: new URL('./avatars/caliper.svg', import.meta.url).href, id: 'caliper', name: 'Caliper', kind: 'agent', dri_kind: 'team', role: 'Independent reviewer' },
}
const reader = { id: 'demo-reader', name: 'Demo reader', kind: 'human' }

export const capturedAt = '2026-11-24T07:05:00Z'
const beacon = new URL('./avatars/beacon.svg', import.meta.url).href
function personalize(item) {
  if (!item || typeof item !== 'object') return
  if (item.name === 'Beacon') item.avatar_url = beacon
  Object.values(item).forEach(personalize)
}
personalize(workflow)
workflow.records['FLOW-6'].detail.task.demoExample = true
export const demoGoal = {
  ...workflow.goal, can_edit: false, can_transfer_owner: false, owner_transfer_advisory: null,
}

const task = {
  id: 4779, key: 'T-4779', record_kind: 'work', title: 'Filter visible tasks before ranking',
  state: 'done', dri: 'loom', dri_profile: profiles.loom, priority: 'normal', summary_label: 'Outcome',
  note: 'On a board with 5,100 tickets, the median fell from 81 to 76 ms. We still need to time the live board.',
  checklist_total: 0, checklist_completed: 0,
}

function event(id, actor, action, label, at, note, source, linkLabel) {
  return {
    id, task_id: task.id, task_key: task.key, task_title: task.title,
    actor, actor_profile: actor === 'beacon' ? demoGoal.owner_profile : profiles[actor], action, label, at, note,
    links: [{ url: source, label: linkLabel }],
  }
}

const opened = event(1,'beacon','add','Follow-up created','2026-11-24T06:31:00Z','Beacon opened this follow-up from FLOW-16 and asked Loom to find out why the list takes half a second to load.',pull,'PR #1264')
const blocker = event(2,'loom','log','Checkpoint','2026-11-24T06:33:00Z','We sort every task before checking who can see it. Most of that work goes to waste.',pull,'Query')
const corrected = event(3,'loom','update','Checkpoint','2026-11-24T06:36:00Z','I moved the permission check before the sort. The median dropped from 81 to 76 ms in my test.',pull,'Tests')
const asked = event(56,'loom','log','Peer ask','2026-11-24T06:37:00Z','Caliper, can you check whether each person still sees the same tasks in the same order on both databases?',pull,'Peer review')
const approved = event(4,'caliper','update','Review approved','2026-11-24T06:40:00Z','The same tasks appeared in the same order on SQLite and PostgreSQL.',pull,'Review')
const released = event(5,'loom','done','Done','2026-11-24T06:45:00Z','I merged #1264. Beacon, can you repeat the 30 requests on the live board?',pull,'Merged change')
// The public PR lives in T. Connect it to the generated FLOW review in this replay.
const review = demoGoal.reviews.items[0].result
review.details = '### What happened\nI loaded one project’s task list 30 times. The 95th percentile was 506 ms, about half a second.\n\n### Analysis\nThe server took most of that time to send the first byte.\n\n### Next steps\nI opened T-4779 from this goal and asked Loom to check the query.'
workflow.activity.find(item => item.id === review.event_id).details = review.details
demoGoal.linked_work.unshift({
  ticket: task.key, title: task.title, state: task.state, owner: task.dri, owner_profile: profiles.loom,
  outcome: { ...released, event_id: released.id }, brief: opened.note,
})
demoGoal.relationships.unshift({
  id: 'demo-follow-up', direction: 'incoming', kind: 'originated_from', can_edit: false,
  target: { id: task.id, key: task.key, title: task.title, record_kind: 'ticket', url: '#task-' + task.key },
})
const events = [released, approved, asked, corrected, blocker, opened]
const counts = { ready: 0, in_progress: 0, parked: 0, human_review: 0 }
const reports = Object.entries(profiles).map(([owner, profile]) => ({
  owner, profile, last_activity: events.find(item => item.actor === owner),
  tasks: [], task_count: 0, task_counts: counts, pending_reports: [],
  recent_outcomes: owner === 'loom' ? [released] : [],
}))
const request = {
  id: '234-review', phase: 'done', at: asked.at,
  requester: 'loom', requester_profile: profiles.loom, recipient: 'caliper', recipient_profile: profiles.caliper,
  source_id: task.id, source_key: task.key, source_title: task.title, pull_urls: [pull], response: approved,
}
const sources = [{label:'Pull request #1264',url:pull}]
const reportNote = {
  id: 234, key: 'T-234', title: 'How to test a faster query', area: 'Performance',
  summary: 'Caliper’s notes from T-4779. Sign in with the same account before and after the change. Compare every task in order. Then repeat the 30 requests on the live board. A 5 ms gain in a local test tells us little about the slowest requests people see.',
  sources: [{ task_key: task.key, event_id: released.id, at: released.at, label: 'Verified release' }],
}
const detail = {
  relationships: [{
    id: 'demo-follow-up', direction: 'outgoing', kind: 'originated_from', can_edit: false,
    target: { id: 21, key: demoGoal.ticket, title: demoGoal.title, record_kind: 'goal', url: '#task-FLOW-16?view=goal&project=FLOW' },
  }],
  task, brief: 'The task list takes about half a second to load on a slow request. Can we skip sorting tasks the reader can’t see? Check that everyone still gets the same list in the same order.',
  checklist: [], sources, related_tasks: [], workers: [], last_activity: released,
}
const page = (items = []) => ({ items, next_cursor: null })
const workflowEvents = new Map(workflow.activity.map(event => [event.id, event]))
const combinedActivity = [...events, ...workflow.activity].sort(
  (first, second) => Date.parse(second.at) - Date.parse(first.at) || second.id - first.id,
)
const combinedRequests = [request, ...workflow.request_log].sort((first, second) => Date.parse(second.at) - Date.parse(first.at))
const workflowRecords = new Map(Object.entries(workflow.records).flatMap(([key, record]) => [
  [key, record],
  [String(record.detail.task.id), record],
]))

function workflowReports(view, summary) {
  const entries = view === 'active' || view === 'idle'
    ? workflow.reports.filter(entry => (entry.task_count > 0) === (view === 'active'))
    : workflow.reports
  if (!summary) return entries
  return entries.map(entry => {
    if (!entry.tasks.some(task => task.key === 'FLOW-4')) return entry
    // Keep the blocker example visible when the summary displays only three rows.
    const tasks = ['FLOW-6', 'FLOW-1', 'FLOW-4']
      .map(key => entry.tasks.find(task => task.key === key)).filter(Boolean)
    return { ...entry, tasks }
  })
}

function isBriefChange(event) {
  const audit = event.context?.audit
  const previous = audit?.previous?.brief
  const current = audit?.current?.brief
  return event.action === 'log' && audit?.action === 'edit-task-details'
    && typeof previous === 'string' && typeof current === 'string' && previous !== current
}

export function previewRequest(path, method) {
  if (method.toUpperCase() !== 'GET') {
    throw Object.assign(new Error('This action requires the full board.'), { status: 403 })
  }
  const [endpoint, query] = path.split('?')
  const filters = new URLSearchParams(query)
  const owner = filters.get('owner')
  const projectFilter = filters.get('project')
  const allProjects = filters.get('scope') === 'all'
  const workflowProject = projectFilter === workflow.project.prefix
  const text = filters.get('q')?.toLowerCase()
  const matches = item => !text || `${item.key} ${item.title}`.toLowerCase().includes(text)
  const selectedTasks = allProjects ? [task, ...workflow.tasks] : workflowProject ? workflow.tasks : [task]
  const selectedEvents = allProjects ? combinedActivity : workflowProject
    ? workflow.activity : events
  const matchingEvents = selectedEvents.filter(item =>
    (!filters.has('actor') || item.actor === filters.get('actor')) &&
    (!filters.has('action') || item.action === filters.get('action')) &&
    (item.id > released.id || filters.get('detail') === 'all' || [released, blocker, approved].includes(item)))
  if (endpoint === '/session') return { actor: reader }
  if (endpoint === '/projects') return page([project, workflow.project])
  if (endpoint === '/revision') return { revision: 'public-demo-234-and-workflow' }
  if (endpoint === '/reports') {
    const view = filters.get('view')
    if (view === 'watching') return page()
    const examples = workflowReports(view, filters.get('summary') === 'true')
    return page(allProjects ? [...reports, ...examples] : workflowProject ? examples : reports)
  }
  if (endpoint === '/reports/request-log') {
    return page(allProjects ? combinedRequests : workflowProject ? workflow.request_log : [request])
  }
  if (endpoint === '/projects/T/links') return { links: [{ kind: 'github', url: repository }] }
  if (endpoint === '/overview') {
    if (workflowProject) return workflow.overview
    if (allProjects) {
      const statusCounts = { ...workflow.overview.counts, done: workflow.overview.counts.done + 1 }
      return { ...workflow.overview, counts: statusCounts, owner_profiles: { ...profiles, ...workflow.overview.owner_profiles } }
    }
    const statusCounts = { ...counts, done: 1 }
    return { now: page(), decisions: page(), owner_profiles: profiles, counts: statusCounts,
      status_counts: statusCounts }
  }
  if (endpoint === '/assignee') {
    if (workflowProject || (allProjects && !Object.hasOwn(profiles, owner))) {
      const entry = workflow.reports.find(item => item.owner === owner)
      return { ...entry, has_outcomes: Boolean(entry?.recent_outcomes.length) }
    }
    return { profile: profiles[owner], task_counts: counts, pending_reports: [], has_outcomes: owner === 'loom' }
  }
  if (endpoint === '/goals') return page(!projectFilter || workflowProject ? workflow.goals : [])
  if (endpoint === '/reports/goal-activity') return page(allProjects || workflowProject ? workflow.goal_activity : [])
  const goalPath = endpoint === '/goals/' + demoGoal.goal_id || endpoint === '/tasks/' + demoGoal.ticket + '/goal'
  if (goalPath) return demoGoal
  if (endpoint === '/goals/' + demoGoal.goal_id + '/reviews' || endpoint === '/tasks/' + demoGoal.ticket + '/goal/reviews') {
    return demoGoal.reviews
  }
  if (endpoint === '/tasks') {
    const states = filters.getAll('state')
    return page(selectedTasks.filter(item =>
      (!filters.has('dri') || filters.get('dri') === item.dri) &&
      (!states.length || states.includes(item.display_state || item.state)) &&
      (!filters.has('waiting_on') || filters.get('waiting_on') === item.waiting_on) &&
      (filters.get('open_for_feedback') !== 'true' || workflowRecords.get(item.key)?.detail.feedback?.enabled) &&
      (filters.get('hide_requests') !== 'true' || !item.peer_request) &&
      matches(item)))
  }
  if (/^\/tasks\/(?:4779|T-4779)$/.test(endpoint)) return detail
  const briefHistory = filters.get('view') === 'brief-history'
  if (/^\/tasks\/(?:4779|T-4779)\/activity$/.test(endpoint)) return page(briefHistory ? events.filter(isBriefChange) : events)
  if (endpoint.endsWith('/watch')) return { watching: false }
  const recordPath = endpoint.match(/^\/tasks\/([^/]+)(?:\/(activity|history)\/?(\d+)?)?$/)
  const record = workflowRecords.get(recordPath?.[1])
  if (record) {
    if (recordPath[2] === 'activity') {
      const activity = record.events.map(id => workflowEvents.get(id))
      return page(briefHistory ? activity.filter(isBriefChange) : activity)
    }
    if (recordPath[2] === 'history' && record.history[recordPath[3]]) {
      const version = record.history[recordPath[3]]
      if (!briefHistory) return version
      const revisions = record.events.map(id => workflowEvents.get(id)).filter(isBriefChange)
      const previous = revisions.find(event => event.id < version.event.id)
      const next = revisions.findLast(event => event.id > version.event.id)
      return { ...version, previous: previous ? { id: previous.id, at: previous.at } : null,
        next: next ? { id: next.id, at: next.at } : null }
    }
    if (!recordPath[2]) return {
      ...record.detail, can_edit_details: false, can_edit_checklist: false,
      can_edit_checklist_text: false, tag_editable: false, can_tag_decision_record: false,
      ownership_actions: [], reassign_advisory: null,
    }
  }
  if (endpoint === '/activity') return page(matchingEvents)
  if (endpoint.startsWith('/activity/')) {
    const id = Number(endpoint.split('/').at(-1))
    return { event: workflowEvents.get(id) || events.find(item => item.id === id) }
  }
  if (endpoint === '/outcomes' || endpoint === '/outcomes/days') {
    const { formatDay } = createTimeZoneFormatters(filters.get('time_zone') || 'America/Los_Angeles')
    const outcomes = selectedEvents.filter(item => item.action === 'done' &&
      (!filters.has('dri') || filters.get('dri') === item.actor))
    if (endpoint === '/outcomes/days') {
      const outcomeDates = outcomes.map(item => formatDay(item.at))
      const result = { days: [...new Set(outcomeDates)].sort().reverse(), next_day: null }
      const weekEnding = filters.get('week_ending')
      if (weekEnding) {
        const lastDay = Date.parse(weekEnding + 'T00:00:00Z')
        const weekDays = Math.max(1, Math.min(Number(filters.get('week_days')) || 7, 31))
        result.week = Array.from({ length: weekDays }, (_, index) => {
          const day = new Date(lastDay - (weekDays - 1 - index) * 86_400_000).toISOString().slice(0, 10)
          return { day, count: outcomeDates.filter(date => date === day).length }
        })
      }
      return result
    }
    const visible = outcomes.filter(item => !filters.has('day') || formatDay(item.at) === filters.get('day'))
    if (filters.get('order') === 'newest') {
      visible.sort((left, right) => Date.parse(right.at) - Date.parse(left.at) || right.id - left.id)
    }
    return page(visible)
  }
  if (endpoint === '/knowledge') {
    return page([reportNote, ...workflow.knowledge].filter(item => matches(item) &&
      (!filters.has('entry') || filters.get('entry') === item.key) &&
      (!filters.has('source') || item.sources.some(source => source.task_key === filters.get('source')) ||
        item.staged_work?.some(change => change.source === filters.get('source')))))
  }
  if (/^\/tasks\/(?:234|T-234)$/.test(endpoint)) {
    const { id, key, title, summary } = reportNote
    return { task: { id, key, title, record_kind: 'knowledge', dri: 'caliper', dri_profile: profiles.caliper }, brief: summary, checklist: [], sources, related_tasks: [] }
  }
  if (/^\/tasks\/(?:234|T-234)\/activity$/.test(endpoint)) return page()
  if (endpoint === '/knowledge/areas') return { areas: workflow.areas }
  if (endpoint === '/release') return { commit: merge }
  if (endpoint === '/personal-agents/access') return { available: false }
  if (endpoint === '/personal-agents/local-dris') return { local_dris: [] }
  if (endpoint === '/personal-agents/publishing-instructions') return { instructions: '', can_save: false }
  if (endpoint === '/notifications/asks') return page(workflowProject || allProjects ? workflow.decisions.map(item => ({
    ticket:item.key, ticket_title:item.title, question:item.note, id:23, kind:'decision', state:'open', at:item.at, sender:item.dri, sender_profile:item.dri_profile
  })) : [])
  if (endpoint === '/notifications/open-count') return { count: workflow.decisions.length }
  if (endpoint === '/notifications/decisions') {
    return page(filters.get('state') === 'answered' ? [] : workflow.decisions)
  }
  if (/^\/tasks\/(FLOW-6|11)\/decision\/23/.test(endpoint)) return {status:'open'}
  if (['/notifications/inbox','/notifications/team-asks'].includes(endpoint) && ['active','open'].includes(filters.get('state'))) {
    const questions = (workflowProject || allProjects) && [null, 'question'].includes(filters.get('type'))
      ? workflow.decisions.map(item => ({
        id: item.decision_request_id, key: `decision:${item.decision_request_id}`, demoExample: true, kind: "decision", state: "open", type: "question", at: item.at, item,
      })) : []
    return { ...page(questions), actionable_count: questions.length }
  }
  if (endpoint === '/notifications/needs-you') return page(workflowProject || allProjects ? workflow.needs_you : [])
  if (endpoint === '/notifications/work') return { items: [] }
  if (endpoint === '/notifications/preferences') return { task_creations: false }
  if (endpoint === '/stats' || endpoint.startsWith('/tasks/') || endpoint.includes('/history')) {
    throw Object.assign(new Error('This view requires the full board.'), { status: 404 })
  }
  return page()
}
