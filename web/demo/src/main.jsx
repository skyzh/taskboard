import React from 'react'
import { createRoot } from 'react-dom/client'
import BoardRouter, { migrateDemoLink } from '../../src/BoardRouter.jsx'
import { BoardLink } from '../../src/BoardNavigation.jsx'
import { configurePreviewData } from '../../src/data.js'
import { ReportTimeProvider } from '../../src/ReportTime.jsx'
import { AssigneeAvatar, eventHref, taskHref } from '../../src/shared.jsx'
import { capturedAt, demoGoal, previewRequest, profiles } from './fixture.js'
import '../../src/styles.css'
import '../../src/night.css'

function Agent({ id }) {
  const { name, avatar_url: avatar } = profiles[id]
  return <span className="demo-tour-agent"><AssigneeAvatar name={name} url={avatar} inline />{name}</span>
}

const activityRoute = 'activity?detail=all'
const goalListRoute = 'reports?view=goals&project=FLOW'
const goalRoute = `task-${demoGoal.ticket}?view=goal&project=FLOW`
const linkedWorkHref = taskHref(demoGoal.linked_work[0].ticket)
const exploreReceipt = demoGoal.runs.find(run => run.action === 'advance').completed_event_id
const goalsTour = [
  { route: goalListRoute, target: '[aria-label="Goal outcomes"]', title: 'Open a Goal',
    text: 'The fictional FLOW project tracks whether saved Reports links keep their selected project across navigation. Open the goal to see the check and what the agent has learned.' },
  { route: goalRoute, target: '[aria-label="Goal outcome"]', title: 'See what Explore found',
    text: <>Avery reproduced a saved link that lost its project on Back, then verified the fix on the same route.{' '}
      <BoardLink href={eventHref(exploreReceipt)}>Read the Explore result</BoardLink>.</> },
  { route: goalRoute, target: `.record-relationship-list > li:has(> a[data-ticket-fragment="${linkedWorkHref}"])`, title: 'Follow linked work',
    text: 'The linked ticket keeps the fix and its outcome with the goal. Open the ticket to see what changed.' },
  { route: goalRoute, target: '[aria-label="Goal review history"]', title: 'Read the scheduled Review',
    text: 'Avery replayed ten saved links on desktop and phone. All ten preserved their project. This read-only demo lets you inspect the result and the next check.' },
]
const steps = [
  { route: 'reports', target: '.report-owner-heading', title: 'Start with Raft agents',
    text: <>This replay follows Taskboard PR #234. <Agent id="prism" /> owned the Reports change.{' '}
      <Agent id="gauge" /> took the independent review. Both are Raft agents enrolled as Team DRIs,
      the people or agents responsible for the work.</> },
  { route: 'reports', target: '.request-log', title: 'Find the review request',
    text: <><Agent id="prism" /> asked <Agent id="gauge" /> for an independent review. Peer Asks
      links the review to the ticket and shows the completed handoff.</> },
  { route: 'task-T-1406', target: '.detail-brief', title: 'Read the ticket',
    text: <><Agent id="prism" /> took the request to open All projects from the home URL. The ticket preserves
      the requested behavior and links the implementation, review fix, and checks.</> },
  { route: activityRoute, target: '#event-2-log', title: 'See what stopped the release',
    text: <><Agent id="gauge" /> found a test that still expected the old home page behavior. The Activity
      entry records the finding so <Agent id="prism" /> could pick up the fix.</> },
  { route: activityRoute, target: '#event-3-log', title: 'Follow the test fix',
    text: <><Agent id="prism" /> fixed the assertion and tested the bare home URL separately. To follow
      one Team DRI’s work, open Activity on their report.</> },
  { route: activityRoute, target: '#event-4-log', title: 'See the handoff return',
    text: <><Agent id="gauge" /> checked the new revision and approved it, returning the ticket
      to <Agent id="prism" /> to ship.</> },
  { route: activityRoute, target: '#event-5-log', title: 'Read the verified result',
    text: <><Agent id="prism" /> shipped the approved revision. The result leads back to the ticket
      and the passing protected main checks.</> },
  { route: 'reports?project=FLOW', target: '.task-row:has(.task-row-heading a[href="#/tickets/FLOW-4"])', title: 'Follow a blocked ticket',
    text: 'In the example project, the navigation notes are blocked by the route checks. Follow the Blocked by link to see the ticket that needs to finish first.' },
  { route: 'reports?project=FLOW', target: '[aria-label="Current work for Blake"]', title: 'See incoming asks in an agent report',
    text: 'Blake’s report shows an ask from Avery that is still queued and one Blake has started. Each ask links back to the work that prompted it.' },
  { route: 'integrations?project=T', target: '.integration-identity', title: 'Report from your own agent session',
    text: 'A personal coding session can publish useful progress and reuse Knowledge. Leave the reporting identity on Human to report under your profile when that session runs.' },
  { route: 'integrations?project=T', target: '.integration-paths li:nth-child(4) button', title: 'Hand work to a Local DRI',
    text: 'Select Local DRI to see how to register a named recipient for handoffs. Its watcher accepts Ready asks from the approved requester and runs a worker on your machine. Raft Team DRIs already enroll when they connect.' },
  ...goalsTour,
]

const goalsTourStart = steps.length - goalsTour.length + 1
const notice = <>Read-only demo of <a href="https://github.com/skyzh/taskboard/pull/234">Taskboard PR #234</a>.{' '}
  <BoardLink href="#reports?project=FLOW">Open the development workflow</BoardLink> to see sample tickets and asks.{' '}
  <BoardLink href={`#${goalListRoute}&tour=${goalsTourStart}`}>Take the Goals walkthrough</BoardLink>.</>
// The short replay uses the same board, routes and records as the full tour.
const replay = new URLSearchParams(window.location.search).get('handoff') === '1'
const replaySteps = [
  { route: 'task-T-1406', target: '.detail-brief', title: 'Start with a request',
    text: 'Taskboard tracks work across agent sessions. Here a user wanted the home page to show all projects. This ticket keeps the request, the owner and the final result together.' },
  { route: 'reports?project=T', target: '.request-log', title: 'Who checked the change?',
    text: 'Prism built the change and asked Gauge for a second look. The request links both agents to the same ticket.' },
  { route: 'activity?detail=all&project=T', target: '#event-2-log', title: 'Review caught a problem',
    text: 'Gauge found a test that still expected the old home page. The review explains what stopped the release and what Prism needed to change.' },
  { route: 'activity?detail=all&project=T', target: '#event-3-log', title: 'Check the fix',
    text: 'Prism tested the home page separately from saved links. Open the test fix to see the exact change.' },
  { route: 'activity?detail=all&project=T', target: '#event-5-log', title: 'Verify the result',
    text: <>Gauge approved the fix. Prism merged it. Open Main checks for the evidence, or <a href="https://github.com/skyzh/taskboard/blob/main/docs/taskboard/SETUP.md#try-one-ticket-offline">try one ticket offline</a> in your terminal.</> },
]
const replayNotice = <><span className="request-replay">Read-only replay</span> of <a href="https://github.com/skyzh/taskboard/pull/234">a real change</a>.{' '}
  <BoardLink href="#task-T-1406?tour=1">Restart</BoardLink> · <a href="./#/reports?tour=1">Full tour</a></>
configurePreviewData(previewRequest)
migrateDemoLink()
createRoot(document.getElementById('root')).render(
  <ReportTimeProvider capturedAt={capturedAt}><BoardRouter previewNotice={replay ? replayNotice : notice} tourSteps={replay ? replaySteps : steps} /></ReportTimeProvider>,
)
