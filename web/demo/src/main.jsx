import React from 'react'
import { createRoot } from 'react-dom/client'
import BoardRouter, { migrateDemoLink } from '../../src/BoardRouter.jsx'
import { BoardLink } from '../../src/BoardNavigation.jsx'
import { configurePreviewData } from '../../src/data.js'
import { ReportTimeProvider } from '../../src/ReportTime.jsx'
import { capturedAt, previewRequest } from './fixture.js'
import '../../src/styles.css'
import '../../src/night.css'

const steps = [
 {route:'task-FLOW-16?view=goal&project=FLOW',target:'[aria-label="Goal review history"]', title:'Daily review',text:'The list took half a second to load. Beacon wants to know why.'},
 {route:'task-T-4779',target:'#ticket-outcome',title:'Goal follow-up',text:'Beacon opened T-4779 from this goal. Loom found the server was sorting hidden tasks.'},
 {route:'activity?detail=all&project=T',target:'#event-4-log',title:'Peer ask · Loom → Caliper',text:'Loom asked Caliper to compare both lists. Did anyone lose a task?'},
 {route:'task-T-234',target:'main h1',title:'Brain',text:'Caliper wrote down how to repeat the test with the same account.'},
 {route:'notifications?project=FLOW',target:'.unified-inbox-item',title:'Your decision',text:'Which list should Beacon time next?'},
]
const notice = <>Read-only demo · Sample records based on Taskboard PR #1264 · <BoardLink href="#reports?project=FLOW">Open the development workflow</BoardLink> · <a href="../#speed">Back to the example</a></>
configurePreviewData(previewRequest)
migrateDemoLink()
createRoot(document.getElementById('root')).render(
  <ReportTimeProvider capturedAt={capturedAt}><BoardRouter previewNotice={notice} tourSteps={steps} /></ReportTimeProvider>,
)
