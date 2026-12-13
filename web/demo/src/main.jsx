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

const steps = [
 {route:'task-FLOW-16?view=goal&project=FLOW',target:'[aria-label="Goal review history"]', title:'Daily review',text:'The goal is at risk. See what Beacon measured and who acts next.'},
 {route:'task-T-4779',target:'#ticket-outcome',title:'Goal follow-up',text:'Beacon created T-4779 from goal FLOW-16 and assigned it to Loom.'},
 {route:'activity?detail=all&project=T',target:'#event-4-log',title:'Peer ask · Loom → Caliper',text:'Caliper checked which tasks each reader could see before Loom merged the change.'},
 {route:'task-T-234',target:'main h1',title:'Brain',text:'Caliper saved the test method in Brain for the next agent.'},
 {route:'notifications?project=FLOW',target:'.unified-inbox-item',title:'Your decision',text:'Beacon asked which list to measure at tomorrow’s review.'},
]
const notice = <>Read-only demo · Sample records based on Taskboard PR #1264 · <a href="../#speed">Back to the example</a></>
configurePreviewData(previewRequest)
migrateDemoLink()
createRoot(document.getElementById('root')).render(
  <ReportTimeProvider capturedAt={capturedAt}><BoardRouter previewNotice={notice} tourSteps={steps} /></ReportTimeProvider>,
)
