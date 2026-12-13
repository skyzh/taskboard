import assert from 'node:assert/strict'
import { test } from 'node:test'
import { boardLinkLocation, legacyDocumentLocation, legacyLocation, pageFragment, routeAddress } from './boardRoutes.js'

test('published page and record links retain their meaning at canonical paths', () => {
  for (const [fragment, path] of [
    ['#board', '/tasks'],
    ['#reports?view=tasks&project=T&dri=Avery', '/reports?view=tasks&project=T&dri=Avery'],
    ['#reports-all?view=tasks&dri=Avery', '/reports?view=tasks&dri=Avery&scope=all'],
    ['#section=queue-heading&project=LAB', '/tasks?project=LAB#queue-heading'],
    ['#reports-all?view=watching', '/reports?view=watching&scope=all'],
    ['#dri=agent%3AAvery&section=outcomes-title&project=T', '/reports/agents/agent%3AAvery?project=T#outcomes-title'],
    ['#task-20', '/tickets/20'], ['#task-LAB-2?history=4', '/tickets/LAB-2?history=4'],
    ['#task-LAB-2?view=goal&project=LAB&goal-event=26', '/tickets/LAB-2?view=goal&project=LAB#goal-event-26'],
    ['#reports?view=goals&scope=all&goal=G-42&goal-event=33', '/reports?view=goals&scope=all&goal=G-42#goal-event-33'],
    ['#knowledge?entry=LAB-8&history=all', '/knowledge/LAB-8?history=all'],
    ['#knowledge-graph?project=LAB&entry=LAB-8', '/knowledge/graph?project=LAB&entry=LAB-8'],
    ['#schedule-R-1?project=LAB', '/schedules/R-1?project=LAB'],
    ['#resources?project=LAB', '/resources?project=LAB'],
    ['#event-26-log?actor=Avery', '/activity/events/26?actor=Avery'],
    ['#notifications?delivery-view=history&recipient=agent%3AAvery&project=T', '/notifications?delivery-view=history&recipient=agent%3AAvery&project=T'],
    ['#reports?view=agent-management&agent=agent%3AAvery&project=T', '/reports?view=agent-management&agent=agent%3AAvery&project=T'],
    ['#notifications-needs-me', '/notifications?view=needs-me'],
    ['#inbox?type=question&project=LAB', '/inbox?type=question&project=LAB'],
    ['#inbox?view=all-asks&project=LAB', '/inbox?view=all-asks&project=LAB'],
    ['#notifications-log?scope=all&kind=ready', '/notifications?scope=all&kind=ready&view=log'],
    ['#search=water+%26+land', '/search?q=water+%26+land'],
    ['#search=water+%26+land&type=activity&project=LAB', '/search?type=activity&project=LAB&q=water+%26+land'],
    ['#search=&type=activity&ticket=LAB-2&activity_type=decision',
      '/search?type=activity&ticket=LAB-2&activity_type=decision'],
    ['#map?project=LAB', '/team-overview?project=LAB#team-overview'],
    ['#now-title?project=LAB', '/team-overview?project=LAB#in-progress-title'],
    ['#now-title?scope=all', '/team-overview?scope=all#in-progress-title'],
    ['#dri=Avery&section=now-title&project=LAB', '/reports/agents/Avery?project=LAB#now-title'],
    ['#parked-title?scope=all', '/team-overview?scope=all#parked-title'],
    ['#closed-title?project=LAB', '/team-overview?project=LAB#closed-title'],
    ['#manage?project=LAB', '/settings?project=LAB&section=permissions'],
  ]) assert.equal(routeAddress(legacyLocation(fragment)), path, fragment)
  assert.deepEqual(legacyLocation('#section=queue-heading&project=LAB'),
    legacyLocation('#board?project=LAB&section=queue-heading'))
  assert.equal(routeAddress(legacyDocumentLocation('#board?state=ready&state=waiting', '?project=T')),
    '/tasks?project=T&state=ready&state=waiting')
  assert.equal(legacyLocation('#checklist-title'), null)
})

test('canonical URLs supply the existing page filters and local anchors', () => {
  for (const [route, search, hash, params, fragment] of [
    ['home', '', '', {}, ''],
    ['reports', '?scope=all&view=watching', '', {}, 'reports-all?view=watching'],
    ['reports', '?view=goal-activity&scope=all', '', {}, 'reports?view=goal-activity&scope=all'],
    ['reports', '?view=goals&scope=all&agent=Avery', '', {}, 'reports?view=goals&scope=all&agent=Avery'],
    ['board', '?project=LAB', '#queue-heading', {}, 'board?project=LAB&section=queue-heading'],
    ['team-overview', '?project=LAB', '#now-title', {}, 'in-progress-title?project=LAB'],
    ['assignee', '?project=LAB', '#outcomes-title', { owner: 'agent:Avery' }, 'project=LAB&dri=agent%3AAvery&section=outcomes-title'],
    ['task', '?history=all', '', { id: 'LAB-1' }, 'task-LAB-1?history=all'],
    ['entry', '?history=2', '', { id: 'LAB-2' }, 'knowledge?history=2&entry=LAB-2'],
    ['knowledge-graph', '?project=LAB&entry=LAB-8', '', {}, 'knowledge-graph?project=LAB&entry=LAB-8'],
    ['schedule', '?project=LAB', '', { id: 'R-7' }, 'schedule-R-7?project=LAB'],
    ['resources', '?project=LAB', '', {}, 'resources?project=LAB'],
    ['event', '?action=done', '', { id: '6' }, 'event-6-log?action=done'],
    ['notifications', '?delivery-view=preview&recipient=agent%3AAvery&project=T', '', {}, 'notifications?delivery-view=preview&recipient=agent%3AAvery&project=T'],
    ['notifications', '?view=log&scope=all', '', {}, 'notifications-log?scope=all'],
    ['inbox', '?inbox-event=20&scope=all', '', {}, 'notifications?inbox-event=20&scope=all'],
    ['inbox', '?view=all-asks&project=LAB', '', {}, 'notifications?view=all-asks&project=LAB'],
    ['notifications', '?view=all-asks&scope=all', '', {}, 'notifications?view=all-asks&scope=all'],
    ['search', '?q=water+%26+land', '', {}, 'search=water+%26+land'],
    ['search', '?q=water+%26+land&type=knowledge&scope=all', '', {}, 'type=knowledge&scope=all&search=water+%26+land'],
  ]) assert.equal(pageFragment(route, { search, hash }, params), fragment, route)
})

test('routes exact same-board documents and legacy links without treating other destinations as app pages', () => {
  const base = new URL('https://board.example/tasks/')
  const current = { pathname: '/tickets/T-4', search: '?project=T' }
  for (const [href, address] of [
    ['https://board.example/tasks/tickets/LAB-2?project=LAB&decision-request=24#decisions-title',
      '/tickets/LAB-2?project=LAB&decision-request=24#decisions-title'],
    ['https://board.example/tasks/?project=OPS#event-7-log?actor=Avery', '/activity/events/7?project=OPS&actor=Avery'],
    ['https://board.example/tasks#task-T-1?history=2', '/tickets/T-1?history=2'],
    ['/tasks/reports/agents/agent%3AAvery?project=OPS#outcomes-title', '/reports/agents/agent%3AAvery?project=OPS#outcomes-title'],
    ['#knowledge?entry=T-8&order=updated', '/knowledge/T-8?order=updated'],
    ['#checklist-title', '/tickets/T-4?project=T#checklist-title'],
  ]) assert.equal(routeAddress(boardLinkLocation(href, base, current)), address, href)
  for (const href of [
    'https://other.example/tasks/tickets/T-1',
    'https://user@board.example/tasks/tickets/T-1',
    'https://board.example/tasks-other/tickets/T-1',
    '/tasks/api/v1/tickets/T-1',
    '/tasks/auth/login',
    '/tasks/assets/index.js',
    '/tasks/knowledge/areas',
    '/tasks/tickets%2FT-1',
  ]) assert.equal(boardLinkLocation(href, base, current), null, href)
  assert.equal(boardLinkLocation('https://board.example/tasks/tickets/T-2', null, current), null)
})
