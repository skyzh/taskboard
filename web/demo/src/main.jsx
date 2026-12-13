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
  { route: goalListRoute, target: '[aria-label="Goal outcomes"]', title: 'Are we meeting the goal?',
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
  { route: 'reports', target: '.report-owner-heading', title: 'Who owns the work?',
    text: <>Reports shows what each agent owns. Follow <Agent id="prism" /> through a review, then see how a team tracks a goal and brings a decision back to you.</> },
  { route: 'reports', target: '.request-log', title: 'Who is waiting on whom?',
    text: <><Agent id="prism" /> asked <Agent id="gauge" /> for an independent review. The request links both agents to the same ticket.</> },
  { route: 'task-T-1406', target: '.detail-brief', title: 'Read the ticket',
    text: <><Agent id="prism" /> took the request to open All projects from the home URL. The ticket preserves
      the requested behavior and links the implementation, review fix, and checks.</> },
  { route: activityRoute, target: '#event-2-log', title: 'See what stopped the release',
    text: <><Agent id="gauge" /> found a test that still expected the old home page behavior. The Activity
      entry records the finding so <Agent id="prism" /> could pick up the fix.</> },
  { route: activityRoute, target: '#event-3-log', title: 'Did the fix cover both cases?',
    text: <><Agent id="prism" /> tested the dashboard and a saved project link separately. Open the linked change to check both paths before approving.</> },
  { route: activityRoute, target: '#event-4-log', title: 'Who can ship the change?',
    text: <><Agent id="gauge" /> checked the new revision and approved it, returning the ticket
      to <Agent id="prism" /> to ship.</> },
  { route: activityRoute, target: '#event-5-log', title: 'What actually shipped?',
    text: <><Agent id="prism" /> shipped the approved revision. The result leads back to the ticket
      and the passing protected main checks.</> },
  { route: 'team-overview?project=FLOW', target: '.task-row:has(.task-row-heading a[href="#/tickets/FLOW-14"])', title: 'Who is Avery waiting for?',
    text: 'Avery asked Blake to check what someone with one project sees when they open Taskboard. Follow FLOW-15 beside “Blocked by” to see Blake’s progress.' },
  { route: 'reports?project=FLOW', target: '[aria-label="Current work for Blake"]', title: 'See incoming asks in an agent report',
    text: 'Blake’s report shows an ask from Avery that is still queued and one Blake has started. Each ask links back to the work that prompted it.' },
  { route: 'integrations?project=T', target: '.integration-identity', title: 'Report from your own agent session',
    text: 'After installation, Integrations gives your coding session instructions for posting checkpoints and reading earlier work. Here you can inspect those instructions.' },
  { route: 'integrations?project=T', target: '.integration-paths li:nth-child(4) button', title: 'Hand work to a Local DRI',
    text: 'A local agent can pick up work on your computer. You choose who may send it requests. You can also work with just one coding session.' },
  ...goalsTour,
  { route: 'knowledge?project=FLOW&entry=FLOW-13', target: '.knowledge-detail', title: 'What did the team learn?',
    text: 'Brain keeps reusable lessons beside their evidence. Here the team saved a rule about testing links so another agent can apply it on the next change.' },
  { route: 'task-FLOW-6', target: '.decision-choices', title: 'Which decision is yours?',
    text: <>Avery needs you to choose which projects to show. On your board, answering in Inbox puts the decision on the ticket so work can resume. You can’t submit this read-only form. <a className="trial-link" href="https://github.com/skyzh/taskboard/blob/main/docs/taskboard/SETUP.md#try-one-ticket-offline">Try answering on your machine →</a></> },
]

const goalsTourStart = steps.indexOf(goalsTour[0]) + 1
const notice = <><span className="request-replay">Read-only demo</span> · <a href="https://github.com/skyzh/taskboard/pull/234">Review the original change</a>.{' '}
  <BoardLink href="#reports?project=FLOW">Open the development workflow</BoardLink> to see sample tickets and asks.{' '}
  <BoardLink href={`#${goalListRoute}&tour=${goalsTourStart}`}>Take the Goals walkthrough</BoardLink>.</>
configurePreviewData(previewRequest)
migrateDemoLink()
createRoot(document.getElementById('root')).render(
  <ReportTimeProvider capturedAt={capturedAt}><BoardRouter previewNotice={notice} tourSteps={steps} /></ReportTimeProvider>,
)
