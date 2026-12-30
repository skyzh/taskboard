import { activityTicketSelector, findActivityTicket, reportTicketSelector, reportTicketRow, findReportTicket } from './reportReturn.js'
import { InboxPreviewEnabled } from './InboxPreview.jsx'
import './inbox-preview.css'
import { usePersonalOption } from './usePersonalOption.js'
import React, { useCallback, useEffect, useEffectEvent, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { BoardLink, useBoardLocation, useContentTitle } from './BoardNavigation.jsx'
import { legacyLocation, routeAddress, teamOverviewAnchor } from './boardRoutes.js'
import { ArrowUpRight, RefreshCw, X } from 'lucide-react'
import { BOARD_SYNC_STALE_MS, queryPath, reloadFrontend, revisionInterval, useResource, watchBoardRevision, watchFrontendBuild } from './data.js'
import About from './About.jsx'
import { AnswerCelebrationsProvider } from './AnswerCelebrations.jsx'
import BoardTour from './BoardTour.jsx'
import { useDemoTour, withoutTour } from './DemoTour.jsx'
import './demo-tour.css'
import BoardViews, { BoardSectionViews, useReportTabs } from './BoardViews.jsx'
import BoardSyncSymbol from './BoardSyncSymbol.jsx'
import { CompactSiteCredit, defaultSiteBranding, SiteCreditFooter } from './SiteBranding.jsx'
import BoardOutage, { BoardOutageContext, ReadPlaceholder } from './BoardOutage.jsx'
import { isBackendError } from './boardAvailability.js'
import AssigneePage, { assigneeReportSections } from './AssigneePage.jsx'
import Goals from './Goals.jsx'
import AgentManagement from './AgentManagement.jsx'
import Integrations from './Integrations.jsx'
import Knowledge, { knowledgeListHref } from './Knowledge.jsx'
import { GlobalKnowledgeGraphPage } from './GlobalKnowledgeGraph.jsx'
import Notifications from './Notifications.jsx'
import PageRefreshAnnouncement, { PageRefreshProvider } from './PageRefresh.jsx'
import MyActivity from './MyActivity.jsx'
import { ReportTime } from './ReportTime.jsx'
import { Outcomes } from './Overview.jsx'
import TeamBriefing from './TeamBriefing.jsx'
import './team-briefing.css'
import { TeamTicketSections, teamTicketSections } from './TicketStateSection.jsx'
import PersonalCodex from './PersonalCodex.jsx'
import Profile from './Profile.jsx'
import ProjectPicker from './ProjectPicker.jsx'
import Blockers from './Blockers.jsx'
import ReportTasks from './ReportTasks.jsx'
import { readPreviewLimit } from './reportPreview.js'
import Reports, { ReportFooter, ReportsHeading, ReportRequests, useReportPreview } from './Reports.jsx'
import Schedules from './Schedules.jsx'
import SectionIndex from './SectionIndex.jsx'
import Resources from './Resources.jsx'
import Settings from './Settings.jsx'
import Stats, { statsProjectOptions, useStatsResource } from './Stats.jsx'
import WaitDependencies from './WaitDependencies.jsx'
import { BoardBrand, BoardMark, notificationLogFilters, ownerHref, profileName, ResourceStatus, schedulesHref, states, useSignInHref } from './shared.jsx'
import { LegacySearchResults, SearchResults, TaskSearch } from './TaskSearch.jsx'
import { searchType, ticketSearchOrigin } from './searchRoutes.js'
import { KnowledgeRecordTools, TaskDetail, WorkLog, WorkQueue } from './Work.jsx'
import { useProjectColor, useTheme } from './theme.js'
import { projectFilters, projectHref, validProject } from './projectScope.js'
import {
  browserTimeZone, createTimeZoneFormatters, readTimeZonePreference, saveTimeZonePreference, TimeZoneContext, useTimeZone,
} from './timeZone.js'

const projectPickerTrigger = '.project-switcher .queue-status-trigger'
const welcomeBannerKey = 'tasks-board.reports-welcome-hidden'
const demoUrl = 'https://skyzh.github.io/taskboard/'
const taskboardSetupUrl = 'https://github.com/skyzh/taskboard/blob/main/docs/taskboard/SETUP.md'

function readWelcomeBannerPreference() {
  try {
    return window.localStorage.getItem(welcomeBannerKey) !== 'true'
  } catch {
    return true
  }
}

function settingsFragment(project, section) {
  const query = new URLSearchParams()
  if (section) query.set('section', section)
  if (project) query.set('project', project)
  return query.size ? `#settings?${query}` : '#settings'
}

function reportFragment(project, assigneeView, defaultProject = 'T', hideRequests = false) {
  const route = project === 'all' ? 'reports-all' : 'reports'
  const params = new URLSearchParams()
  if (project !== defaultProject && project !== 'all') params.set('project', project)
  if (assigneeView) params.set('view', assigneeView)
  if (hideRequests) params.set('hide_requests', 'true')
  return params.size ? `${route}?${params}` : route
}

function fragmentId(fragment, pattern) {
  const match = fragment.match(pattern)
  const id = match ? Number(match[1]) : null
  return Number.isSafeInteger(id) ? id : null
}

const teamTicketSelector = '.task-row-heading a[data-ticket-fragment]'
const scheduleAnchor = /^schedule-(R-[1-9]\d{0,18})$/
const revealCancelKeys = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' ', 'Tab'])

function loadingBefore(target, loadingSections) {
  const section = target.closest('section[aria-labelledby]')
  return loadingSections.some(loading =>
    section?.contains(loading) || (loading.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING))
}

function canScrollBy(distance) {
  const root = document.scrollingElement
  return distance <= root.scrollHeight - root.clientHeight - root.scrollTop + 1
}

function anchorFits(target) {
  const padding = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) || 0
  const margin = parseFloat(getComputedStyle(target).scrollMarginTop) || 0
  return canScrollBy(target.getBoundingClientRect().top - padding - margin)
}

function useFragment(preview) {
  const board = useBoardLocation()
  const rawFragment = board?.rawFragment ?? window.location.hash.slice(1)
  const fragment = preview ? withoutTour(rawFragment) : rawFragment
  const reveal = board?.reveal ?? true
  const explicitAnchor = board?.location.hash.slice(1)
  const navigationKey = board?.location.key
  const reportTab = board?.location.state?.reportTab
  const reportReturn = useRef(null)
  const onTeam = board?.route === 'team-overview'
  const onActivity = board?.route === 'my-activity'
  useEffect(() => {
    if (!navigationKey || (!onTeam && !onActivity && !/^reports(?:-all)?(?:\?|$)/.test(fragment))) return
    function remember(event) {
      const selector = onActivity ? activityTicketSelector
        : onTeam ? `section.feed-section ${teamTicketSelector}` : reportTicketSelector
      const link = event.target.closest(selector)
      if (link && !event.detail && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
        reportReturn.current = onTeam || onActivity
          ? { navigationKey, href: link.href, section: link.closest('section').getAttribute('aria-labelledby'),
              eventId: link.closest('[data-event-id]')?.dataset.eventId, top: link.getBoundingClientRect().top }
          : { navigationKey, href: link.href, row: reportTicketRow(link), activity: link.hasAttribute('data-report-activity') }
      } else reportReturn.current = null
    }
    document.addEventListener('click', remember, true)
    return () => document.removeEventListener('click', remember, true)
  }, [fragment, navigationKey, onTeam, onActivity])
  const previousFragment = useRef(fragment)
  useEffect(() => {
    const previous = previousFragment.current
    previousFragment.current = fragment
    if ((!fragment && !explicitAnchor) || !reveal || rawFragment !== fragment) return
    const [base, query] = fragment.split('?', 2)
    const params = new URLSearchParams(query ?? fragment)
    if (base === 'knowledge-graph' && !explicitAnchor && window.history.state?.globalGraphLink) return
    if (base === 'knowledge' && params.has('entry') && !params.has('history') && params.get('view') === 'full') return
    if (!explicitAnchor && base === 'knowledge' && params.has('entry') && previous.startsWith('knowledge?')) {
      const before = new URLSearchParams(previous.split('?', 2)[1])
      if (before.get('view') === 'full') {
        before.delete('view')
        if (before.toString() === params.toString()) return
      }
    }
    const section = params.get('section') || (base === 'settings' && params.has('prompt') ? 'agent-prompts' : null)
    let anchor = /^(?:task-|event-|activity$)/.test(base) || scheduleAnchor.test(base) ? base : fragment
    if (fragment.startsWith('notifications-')) anchor = 'notifications'
    if (base === 'reports-all' || base === 'reports') anchor = 'reports'
    if (['board', 'stats', 'knowledge', 'knowledge-graph', 'integrations', 'settings', 'notifications', 'my-activity',
      'team-overview'].includes(base)) anchor = base
    if (base === 'knowledge' && (params.has('entry') || params.has('ticket'))) anchor = 'knowledge-detail'
    if (base.startsWith('task-') && params.has('decision-request') && !params.has('history')
      && params.get('view') !== 'progression') anchor = 'ticket-question'
    anchor = teamOverviewAnchor(base) || (['work-log-title', 'queue-heading'].includes(base) ? base : anchor)
    const targetId = explicitAnchor || (params.get('dri') && params.get('view') !== 'tasks' ? section || 'assignee-title'
      : params.get('search')?.trim() ? 'search-results' : params.has('schedules') ? 'schedules' : section || anchor)
    const teamOverview = board?.route === 'team-overview' || (!board && !params.has('dri')
      && (base === 'team-overview' || teamOverviewAnchor(base)))
    const id = (teamOverview && teamOverviewAnchor(targetId)) || targetId
    const alignReport = reportTab && !explicitAnchor && id === 'reports'
    const returning = reportReturn.current?.activity ? previous.startsWith('event-') : previous.startsWith('task-')
    const restore = (onTeam || !explicitAnchor) && returning && reportReturn.current?.navigationKey === navigationKey
      ? reportReturn.current : null
    const waitForSections = restore || alignReport || (section && params.has('dri')) || teamOverviewAnchor(id)

    function revealAnchor() {
      if (restore?.section) {
        // Back to a fragment can give the section heading native focus before rows arrive.
        const active = document.activeElement
        if (active !== document.body && !(teamOverviewAnchor(explicitAnchor) && active?.id === explicitAnchor)) return true
        const section = document.getElementById(restore.section)?.closest('section')
        if (!section) return onActivity
        const loadingSections = [...document.querySelectorAll('main [data-section-loading]')]
        if (loadingBefore(section, loadingSections)) return false
        const link = onActivity ? findActivityTicket(section, restore)
          : [...section.querySelectorAll(teamTicketSelector)]
            .find(item => item.href === restore.href && item.getClientRects().length)
        if (link) {
          const distance = link.getBoundingClientRect().top - restore.top
          // Later sections can still extend the available scroll range.
          if (loadingSections.length && !canScrollBy(distance)) return false
          link.focus({ preventScroll: true })
          window.scrollBy(0, distance)
        }
        return true
      }
      if (restore) {
        if (document.querySelector('.reports-summary [data-section-loading]')) return false
        const destination = findReportTicket(document, restore) || (restore.activity && document.querySelector(
          '.reports-summary .report-sort > button, .reports-summary [role="status"] button, ' +
          '.reports-summary [role="status"][tabindex], main section[aria-label="Project"] a'))
        if (destination) {
          destination.focus({ preventScroll: true })
          destination.scrollIntoView({ block: 'center' })
          return true
        }
      }
      const welcome = !explicitAnchor && id === 'reports' && ['reports', 'reports-all'].includes(base)
        ? document.querySelector('.reports-welcome') : null
      const target = welcome || document.getElementById(id)
      if (!target) return false
      const pageControls = alignReport ? document.querySelector('.board-section-views') : !explicitAnchor && id === base &&
        document.querySelector('.project-scope-bar, .board-section-views')
      // Keep keyboard focus on Back to detail while revealing the record it belongs to.
      const graphTitle = id === 'record-graph' && target.closest('.record-detail-frame')?.querySelector('.record-ticket-title')
      const scrollTarget = welcome || pageControls || graphTitle || target
      if (waitForSections) {
        const loadingSections = [...document.querySelectorAll('main [data-section-loading]')]
        if (loadingBefore(target, loadingSections)) return false
        // An empty target can be too close to the initial bottom of the page to align.
        if (loadingSections.length && !anchorFits(scrollTarget)) return false
      }
      const directSchedules = id === 'schedules' && !explicitAnchor && navigationKey === 'default'
      if (!directSchedules && (target.tabIndex >= 0 || target.hasAttribute('tabindex'))) {
        target.focus({ preventScroll: true })
      }
      if (welcome || (['knowledge', 'knowledge-graph'].includes(base) && !explicitAnchor)) window.scrollTo(0, 0)
      else if (alignReport && pageControls?.matches('[data-report-tabs]')) {
        // A sticky tab row is already visible even when its content is far above the viewport.
        const content = target.closest('.reports')
        const header = document.querySelector('.app-header')
        const navigation = pageControls.closest('.report-navigation') || pageControls
        if (content) window.scrollBy(0, content.getBoundingClientRect().top - (header?.getBoundingClientRect().bottom || 0)
          - navigation.offsetHeight - parseFloat(getComputedStyle(navigation).marginBottom))
      } else scrollTarget.scrollIntoView({ block: 'start' })
      return true
    }
    if (!waitForSections && revealAnchor()) return
    let frame
    const observer = new MutationObserver(check)
    const input = new AbortController()
    function stop() {
      observer.disconnect()
      input.abort()
      window.cancelAnimationFrame(frame)
    }
    function revealWhenReady() {
      if (revealAnchor()) stop()
    }
    function check() {
      if (!waitForSections) return revealWhenReady()
      // Run after the DOM commit and the browser's native history scroll.
      window.cancelAnimationFrame(frame)
      frame = window.requestAnimationFrame(revealWhenReady)
    }
    observer.observe(document.getElementById('root'), { childList: true, subtree: true })
    if (waitForSections) {
      const options = { capture: true, passive: true, signal: input.signal }
      for (const event of ['wheel', 'touchmove', 'pointerdown']) window.addEventListener(event, stop, options)
      window.addEventListener('keydown', event => {
        if (revealCancelKeys.has(event.key)) stop()
      }, options)
      check()
    }
    return stop
  }, [fragment, reveal, rawFragment, explicitAnchor, navigationKey, reportTab, onTeam, onActivity])
  return [fragment, rawFragment]
}

const legacySections = [...teamTicketSections, { id: 'outcomes-title', title: 'Outcomes' }]

function ReportNavigation({ sections, inline, picker, children, onMount }) {
  const navigation = useRef(null)
  const hasPicker = Boolean(picker)
  useLayoutEffect(() => {
    const row = navigation.current
    onMount(row)
    const header = document.querySelector('.app-header')
    const style = document.documentElement.style
    function shouldPin() {
      return hasPicker || row.getBoundingClientRect().top <= header.getBoundingClientRect().bottom + 1
    }
    function checkPin() {
      if (shouldPin() !== row.hasAttribute('data-pinned')) measure()
    }
    function measure() {
      // Decide before changing layout. Keep the expanded footprint in the
      // document, but reserve only the visible sticky height for anchor jumps.
      const pinned = shouldPin()
      // Inline agent tabs already occupy one row. Unpinning the promoted
      // picker for a layout read can move the browser's scroll anchor.
      if (inline) {
        row.style.removeProperty('--report-reserve')
        row.toggleAttribute('data-pinned', pinned)
        style.setProperty('--report-navigation-height', `${row.getBoundingClientRect().height}px`)
        return
      }
      row.removeAttribute('data-pinned')
      row.style.removeProperty('--report-reserve')
      const expanded = row.getBoundingClientRect().height
      // Keep the scroll range intact even during the compact layout read at the bottom.
      if (pinned) row.style.setProperty('--report-reserve', `${expanded}px`)
      row.toggleAttribute('data-pinned', pinned)
      const height = row.getBoundingClientRect().height
      row.style.setProperty('--report-reserve', `${expanded - height}px`)
      style.setProperty('--report-navigation-height', `${height}px`)
    }
    measure()
    const resize = new ResizeObserver(measure)
    for (const element of [header, row]) resize.observe(element)
    window.addEventListener('scroll', checkPin, { passive: true })
    return () => {
      window.removeEventListener('scroll', checkPin)
      resize.disconnect()
      onMount(null)
      style.removeProperty('--report-navigation-height')
    }
  }, [hasPicker, sections, inline, onMount])

  return <div className="report-navigation" data-inline={inline || undefined} ref={navigation}>
    {picker}
    {children}
  </div>
}

function TeamSectionIndex({ scope, headingsReady, counts }) {
  const sections = legacySections.map(item => ({ ...item, count: counts?.[item.state] }))
  return (
    <SectionIndex sections={sections} hrefFor={id => projectHref(`#${id}`, scope)}
      label="Board sections" headingsReady={headingsReady} revealActive />
  )
}

function BoardFreshness({ connection, state }) {
  const { checkedAt, source } = connection
  return (
    <span className="profile-freshness">
      <BoardSyncSymbol state={state} />
      <span>
        {checkedAt && state !== 'success' && <span className="visually-hidden">
          {syncLabel[state]}. </span>}
        {checkedAt ? <>{source === 'socket' ? 'Updated at ' : 'Checked at '}<ReportTime at={checkedAt} /></>
          : syncLabel[state]}
      </span>
    </span>
  )
}

const syncLabel = {
  pending: 'Checking for updates…',
  error: 'Updates interrupted',
  expired: 'Sync is out of date',
}

function connectionStatus({ checkedAt, checking, stale }) {
  return stale ? syncLabel.error : !checkedAt && checking ? syncLabel.pending : ''
}

function useBoardUpdateState({ checkedAt, checking, stale }) {
  const [expiredAt, setExpiredAt] = useState(null)
  useEffect(() => {
    if (!checkedAt) return
    const remaining = Date.parse(checkedAt) + BOARD_SYNC_STALE_MS - Date.now()
    const timer = window.setTimeout(() => setExpiredAt(checkedAt), Math.max(0, remaining))
    return () => window.clearTimeout(timer)
  }, [checkedAt])
  if (checkedAt && expiredAt === checkedAt) return 'expired'
  if (stale) return 'error'
  return checkedAt && !checking ? 'success' : 'pending'
}

function BoardUpdateIndicator({ connection, state }) {
  const id = useId()
  const [dismissed, setDismissed] = useState(false)
  const { formatTimestamp } = useTimeZone()
  const { checkedAt, source } = connection
  return (
    <span className="board-update" data-dismissed={dismissed}
      onPointerEnter={() => setDismissed(false)}>
      <button type="button" className="board-update-trigger" data-fresh={state === 'success'} aria-label="Board updates" aria-describedby={id}
        onFocus={() => setDismissed(false)} onClick={event => event.currentTarget.focus()}
        onKeyDown={event => {
          if (event.key === 'Escape') setDismissed(true)
        }}>
        <BoardSyncSymbol state={state} />
      </button>
      <span id={id} className="board-update-tooltip" role="tooltip">
        {state === 'expired' && connection.stale && <span>{syncLabel.error}</span>}
        {syncLabel[state] && <span>{syncLabel[state]}</span>}
        {checkedAt && <span>{source === 'socket' ? 'Updated at ' : 'Checked at '}
          <time dateTime={checkedAt}>{formatTimestamp(checkedAt)}</time>
        </span>}
      </span>
    </span>
  )
}

function FrontendReloadButton() {
  const [blocked, setBlocked] = useState(false)
  const id = useId()
  return (
    <span className="frontend-reload">
      <button type="button" className="frontend-reload-trigger" aria-label="Reload to update"
        aria-describedby={blocked ? id : undefined} title="Reload to update"
        onClick={() => setBlocked(!reloadFrontend())} onBlur={() => setBlocked(false)}
        onKeyDown={event => { if (event.key === 'Escape') setBlocked(false) }}>
        <RefreshCw size={16} aria-hidden="true" />
        <span>Reload to update</span>
      </button>
      <span id={id} role="status" className={blocked ? 'frontend-reload-message' : 'visually-hidden'}>
        {blocked && 'Finish or discard your edits and let pending changes finish before reloading.'}
      </span>
    </span>
  )
}

export default function App(props) {
  return <PageRefreshProvider><Board {...props} /></PageRefreshProvider>
}

function Board({ previewNotice, tourSteps, readSession, branding = defaultSiteBranding }) {
  const preview = Boolean(previewNotice)
  const board = useBoardLocation()
  const [fragment, rawFragment] = useFragment(preview)
  const navigate = board?.navigate
  const login = useSignInHref(`#${fragment}`)
  const writeFilterFragment = (next, replace) => navigate?.(next, { replace, reveal: false })
  const demoTour = useDemoTour(rawFragment, tourSteps, navigate)
  const theme = useTheme()
  const main = useRef(null)
  const tourTrigger = useRef(null)
  const tourOrigin = useRef('')
  const restoreTourFocus = useRef(false)
  const [tour, setTour] = useState(null)
  const tourLocation = tour && legacyLocation(fragment)
  const tourIndex = tourLocation ? tour.findIndex(step =>
    routeAddress(legacyLocation(step.route)) === routeAddress(tourLocation)) : -1
  const tourStep = tour?.[tourIndex]
  useEffect(() => {
    if (tour && !tourStep) setTour(null)
  }, [tour, tourStep])
  useLayoutEffect(() => {
    if (!restoreTourFocus.current || tour) return
    const current = legacyLocation(fragment)
    if (!current || routeAddress(current) !== routeAddress(legacyLocation(tourOrigin.current))) return
    restoreTourFocus.current = false
    const trigger = tourTrigger.current || main.current
    trigger?.focus({ preventScroll: true })
  }, [fragment, tour])
  const [showWelcomeBanner, setShowWelcomeBanner] = useState(() => preview || readWelcomeBannerPreference())
  function chooseWelcomeBanner(show) {
    setShowWelcomeBanner(show)
    if (preview) return
    try {
      if (show) window.localStorage.removeItem(welcomeBannerKey)
      else window.localStorage.setItem(welcomeBannerKey, 'true')
    } catch {
      // The preference still applies to the current page.
    }
  }
  const [timeZonePreference, setTimeZonePreference] = useState(readTimeZonePreference)
  const timeZone = timeZonePreference || browserTimeZone
  const timeZoneFormatters = useMemo(() => createTimeZoneFormatters(timeZone), [timeZone])
  const [taskAnchor, taskContext] = fragment.split('?', 2)
  const scheduleId = taskAnchor.match(scheduleAnchor)?.[1]
  const taskParams = new URLSearchParams(taskContext)
  const recordHistory = taskParams.get('history')
  const recordView = taskParams.get('view')
  const progression = recordView === 'progression'
  const namedTask = taskAnchor.match(/^task-([A-Z][A-Z0-9]{0,7}-[1-9]\d{0,18})$/)?.[1]
  const goalTicket = recordView === 'goal' ? namedTask : undefined
  const scheduleTicket = recordView === 'schedule' ? namedTask : undefined
  const scheduleProject = scheduleId || scheduleTicket ? taskParams.get('project') : null
  const selected = namedTask || fragmentId(taskAnchor, /^task-([1-9]\d*)$/)
  const decisionScope = selected && taskParams.get('decision-scope')
  const decisionProject = validProject(decisionScope) ? decisionScope : undefined
  const decisionParams = selected ? taskParams.getAll('decision-request') : []
  const decisionRequest = decisionParams.length === 0 ? undefined
    : decisionParams.length === 1 && /^[1-9]\d{0,18}$/.test(decisionParams[0]) ? decisionParams[0] : null
  const requestParam = selected && taskParams.get('attention-request')
  const attentionRequest = /^[1-9]\d{0,18}$/.test(requestParam || '') ? requestParam : undefined
  const fromSearch = selected ? ticketSearchOrigin(taskParams) : null
  const [lastScope, rememberScope] = useState(null)
  const reportsParams = !fragment || goalTicket || ['reports', 'reports-all'].includes(taskAnchor) ? taskParams : null
  const requestedReportsProject = reportsParams?.get('project')
  const requestedAssigneeView = reportsParams?.get('view')
  const hideReportRequests = reportsParams?.get('hide_requests') === 'true'
  const questionPage = (taskAnchor === 'notifications' && taskParams.get('type') === 'question')
    || Boolean((attentionRequest || decisionRequest) && taskParams.has('inbox-at'))
  const [questionStartup] = useState(questionPage)
  const [sessionPath] = useState(() => !preview && (reportsParams || taskAnchor === 'stats' || questionStartup)
    ? '/session?revision=true' : '/session')
  const sessionResource = useResource(sessionPath, 0, { reader: readSession })
  const canWatch = ['human', 'agent'].includes(sessionResource.data?.actor?.kind)
  const legacyGoalActivity = requestedAssigneeView === 'goal-activity'
  const askPreview = usePersonalOption('needs-you-ask-preview', sessionResource.data?.actor?.id, true)
  const showAskPreview = canWatch && askPreview.enabled
  const reportTabs = useReportTabs(canWatch)
  const firstTab = reportTabs.tabs[0]
  const initialTab = !preview && !fragment ? firstTab[0] : null
  const watching = initialTab === 'watching' || requestedAssigneeView === 'watching'
  const assigneeView = watching && canWatch ? 'watching'
    : !preview || ['all', 'idle', 'recent'].includes(requestedAssigneeView) ? 'all' : 'active'
  const showGoals = initialTab === 'goals' || Boolean(goalTicket) || requestedAssigneeView === 'goals' || legacyGoalActivity
  const showAgentManagement = requestedAssigneeView === 'agent-management'
  const showWaitDependencies = requestedAssigneeView === 'dependencies'
  const home = !preview && (initialTab === 'home' || requestedAssigneeView === 'home')
  const reportTasks = !preview && (initialTab === 'team-overview' || requestedAssigneeView === 'tasks')
  const blockers = !preview && (initialTab === 'blockers' || requestedAssigneeView === 'blockers')
  const namedReports = blockers || home || reportTasks || showAgentManagement || showWaitDependencies || showGoals
  const goalAgent = reportsParams?.get('agent')
  const goalKey = legacyGoalActivity ? null : reportsParams?.get('goal')
  const legacyGoal = reportsParams?.get(legacyGoalActivity ? 'goal' : 'legacy')
  const goalFrom = reportsParams?.get('from')
  const goalSummaryView = ['active', 'all', 'watching'].includes(goalFrom) ? goalFrom : undefined
  useEffect(() => {
    if (!legacyGoalActivity) return
    const target = new URLSearchParams(taskContext)
    target.set('view', 'goals')
    target.delete('goal')
    if (legacyGoal) target.set('legacy', legacyGoal)
    navigate?.(`reports?${target}`, { replace: true, reveal: false, preserveHash: true })
  }, [legacyGoalActivity, legacyGoal, navigate, taskContext])
  const allReports = !fragment || taskAnchor === 'reports-all'
  const [preferredReportsMode, rememberReportsMode] = useState(allReports ? 'reports-all' : 'reports')
  const linkedEvent = fragmentId(taskAnchor, /^event-([1-9]\d*)-log$/)
  const [queueFilters, setQueueFilters] = useState({})
  const [queueLayout, setQueueLayout] = useState('list')
  const [phoneColumn, setPhoneColumn] = useState('ready')
  const rosterPages = useRef({})
  const reportControls = useRef(null)
  const kanbanNavigation = useRef({})
  const listNavigation = useRef({})
  const queueReturn = useRef(null)
  const scheduleReturn = useRef(null)
  const [waitingLabel, setWaitingLabel] = useState('')
  const [appliedQueueLink, setAppliedQueueLink] = useState(null)
  const [revision, setRevision] = useState(0)
  const [initialConfirmed, setInitialConfirmed] = useState(false)
  const contentRevision = initialConfirmed && revision === 1 ? 0 : revision
  const questionRevision = questionPage ? contentRevision : revision
  const [connection, setConnection] = useState({ stale: false })
  const syncState = useBoardUpdateState(connection)
  const revisionWatcher = useRef(null)
  const [updateAvailable, setUpdateAvailable] = useState(false)
  const sessionUnavailable = isBackendError(sessionResource.lastError)
  const boardUnavailable = !preview && (sessionUnavailable || connection.backendUnavailable)
  const websocket = sessionResource.data?.websocket_revisions === true
  const [savedActor, setSavedActor] = useState(null)
  const session = savedActor ? { ...sessionResource, data: { ...sessionResource.data, actor: savedActor } } : sessionResource
  const previewKey = 'tasks-board.report-preview.' + (session.data?.actor?.id ?? 'public')
  const [previewChoice, setPreviewChoice] = useState(null)
  const previewLimit = useMemo(() => previewChoice?.key === previewKey
    ? previewChoice.value : readPreviewLimit(previewKey), [previewChoice, previewKey])
  function choosePreviewLimit(value) {
    setPreviewChoice({ key: previewKey, value })
    try {
      window.localStorage.setItem(previewKey, String(value))
    } catch {
      // Keep the selection for this visit when storage is unavailable.
    }
  }
  const hasSession = Boolean(session.data?.actor)
  const signInProvider = session.data?.sign_in_provider
  const needsMemberSignIn = !hasSession && ['oidc', 'external'].includes(signInProvider)
  const appHeader = useRef(null)
  const isAgent = session.data?.actor?.kind === 'agent'
  const isHuman = session.data?.actor?.kind === 'human'
  const verified = isAgent || isHuman
  const portalReader = session.data?.actor?.kind === 'portal'
  const sharedProjectViewsAvailable = !preview && (verified || portalReader)
  const goalsAvailable = preview || sharedProjectViewsAvailable
  const params = new URLSearchParams(taskContext ?? fragment)
  const logFilters = notificationLogFilters(fragment)
  const owner = reportTasks ? null : params.get('dri')
  const knowledgeFilters = taskAnchor === 'knowledge' ? new URLSearchParams(taskContext) : null
  const knowledgeOrder = !preview && knowledgeFilters?.get('order') === 'updated' ? 'updated' : ''
  const requestedAreaOrder = knowledgeFilters?.get('area-order')
  const knowledgeAreaOrder = ['newest', 'oldest'].includes(requestedAreaOrder) ? requestedAreaOrder : ''
  const statsFilters = taskAnchor === 'stats' ? new URLSearchParams(taskContext) : null
  const requestedStatsPeriod = statsFilters?.get('period')
  const statsPeriod = ['hour', 'week'].includes(requestedStatsPeriod) ? requestedStatsPeriod : 'day'
  const search = selected ? '' : params.get('search')?.trim() || ''
  let view = 'board'
  if (board) {
    const recordViews = { home: 'reports', event: 'activity', entry: 'knowledge', schedule: 'schedules', inbox: 'notifications' }
    view = recordViews[board.route] || board.route
  } else {
    if (owner) view = 'assignee'
    else if (search || (!preview && !selected && params.has('search'))) view = 'search'
    else if (!fragment || taskAnchor === 'reports' || allReports) view = 'reports'
    else if (taskAnchor === 'settings' || taskAnchor === 'manage') view = 'settings'
    else if (taskAnchor === 'integrations') view = 'integrations'
    else if (fragment === 'personal-codex') view = 'personal-codex'
    else if (fragment === 'about') view = 'about'
    else if (taskAnchor === 'knowledge') view = 'knowledge'
    else if (scheduleId || params.has('schedules')) view = 'schedules'
    else if (taskAnchor === 'resources') view = 'resources'
    else if (taskAnchor === 'stats') view = 'stats'
    else if (logFilters || ['inbox', 'notifications', 'notifications-needs-me'].includes(taskAnchor)) view = 'notifications'
    else if (taskAnchor === 'my-activity' && isAgent) view = 'my-activity'
    else if (linkedEvent || taskAnchor === 'activity' || taskAnchor === 'work-log-title') view = 'activity'
    else if (selected) view = 'task'
    else if (params.get('section') === 'team-overview' || taskAnchor === 'team-overview' || teamOverviewAnchor(taskAnchor)) {
      view = 'team-overview'
    }
  }
  if (reportTasks) view = 'team-overview'
  // Old section links still open the requested content on the original route.
  const oldSection = board?.location.hash.slice(1) || taskAnchor
  const oldBriefing = view === 'team-overview' && oldSection === 'briefing-title'
  if (goalTicket) view = 'reports'
  else if (scheduleTicket) view = 'schedules'
  const ticketDetail = view === 'task' || Boolean(goalTicket)
  const detailView = ticketDetail || (showGoals && Boolean(goalKey || legacyGoal))
  useContentTitle(!preview && view === 'team-overview' ? 'Tasks' : view === 'reports' && (blockers ? 'Blockers' : home ? 'Ongoing' : showWaitDependencies ? 'Dependencies' : showAgentManagement ? 'Agent management'
    : showGoals ? 'Goals' : assigneeView === 'watching' ? 'Watching' : null))
  const globalSearch = !preview && view === 'search'
  const resultType = globalSearch ? searchType(params.get('type')) : ''
  const activitySearch = resultType === 'activity' ? {
    ticket: params.get('ticket')?.trim() || '', activityType: params.get('activity_type')?.trim() || '',
  } : {}
  const supportsAllProjects = globalSearch || (!showAgentManagement && ['reports', 'board', 'activity', 'team-overview',
    'knowledge', 'knowledge-graph', 'stats', 'notifications', 'my-activity', 'schedules', 'assignee', 'task'].includes(view))
  const scopedView = supportsAllProjects || namedReports || ['task', 'resources'].includes(view)
  const canSelectProject = scopedView || ['settings', 'integrations'].includes(view)
  const publicBoard = !preview && !needsMemberSignIn && !sessionResource.pending && !sessionUnavailable
  const publicKnowledge = publicBoard && portalReader
  const publicProjectView = publicBoard && (['assignee', 'board', 'reports', 'schedules', 'resources', 'task'].includes(view)
    || (['knowledge', 'knowledge-graph'].includes(view) && publicKnowledge)
    || (view === 'integrations' && params.has('project')))
  const summaryView = !preview && view === 'reports' && !namedReports
  const canReadProjects = hasSession || publicProjectView
  // The directory authorizes its own request. Keep its result behind the existing session gate.
  const startProjectsWithSession = summaryView && !questionStartup && sessionResource.pending
  const projectList = useResource(canReadProjects || startProjectsWithSession ? '/projects' : null,
    questionStartup ? contentRevision : revision)
  const projectDirectory = canReadProjects ? projectList.data : undefined
  const visibleProjects = projectDirectory?.items
  const defaultProject = projectDirectory?.default_project
    || visibleProjects?.find(entry => entry.prefix === 'T')?.prefix || visibleProjects?.[0]?.prefix || 'T'
  const projectsPending = !visibleProjects && !projectList.error && (sessionResource.pending || hasSession || publicProjectView)
  const hasProjectChoices = visibleProjects?.length > 1
  // Bare Knowledge bookmarks keep their entry's project. Links from the browser carry its filters.
  const bareKnowledgeEntry = knowledgeFilters?.get('entry') &&
    ['project', 'scope', 'q', 'order'].every(key => !knowledgeFilters.has(key))
  const recordScope = (ticketDetail || scheduleTicket) && (params.has('project') || params.get('scope') === 'all')
  const recordProject = (recordScope ? undefined : namedTask?.split('-')[0]) || (bareKnowledgeEntry
    ? knowledgeFilters.get('entry').match(/^([A-Z][A-Z0-9]{0,7})-\d+$/)?.[1] : undefined)
  const requestedProject = recordProject || (canSelectProject ? params.get('project') : null)
  const defaultsToAll = globalSearch || (['activity', 'knowledge', 'knowledge-graph', 'stats', 'notifications',
    'my-activity'].includes(view) && !logFilters)
  const allProjectRead = !requestedProject && supportsAllProjects &&
    (allReports || params.get('scope') === 'all' || defaultsToAll)
  // Legacy list links without a scope keep their board default across history navigation.
  const project = requestedProject || defaultProject
  const activeProject = visibleProjects?.find(item => item.prefix === project)
  const needsProjectLookup = Boolean(!preview && requestedProject && validProject(requestedProject)
    && visibleProjects && !activeProject)
  const projectLookup = useResource(needsProjectLookup
    ? `/projects/${encodeURIComponent(requestedProject)}` : null, revision)
  const historicalProject = projectLookup.data?.project
  const lookupUnavailable = [401, 403, 404].includes(projectLookup.error?.status)
  const lookupPending = needsProjectLookup && !historicalProject
    && (projectLookup.pending || (projectLookup.error && !lookupUnavailable))
  const projectUnavailable = !recordProject && requestedProject && (!validProject(requestedProject)
    || (visibleProjects && !activeProject && !historicalProject && !lookupPending))
  const scopePending = Boolean(requestedProject && !recordProject && canSelectProject && !preview &&
    (lookupPending || projectsPending || (hasSession && projectList.error && !visibleProjects)))
  const scope = scopedView && !projectUnavailable
    ? allProjectRead ? 'all' : (requestedProject || (visibleProjects && project)) : undefined
  const rememberedScope = lastScope === 'all' || !visibleProjects
    || visibleProjects.some(item => item.prefix === lastScope) ? lastScope : undefined
  const navigationScope = needsProjectLookup ? (rememberedScope || defaultProject)
    : scopedView ? scope : requestedProject && !projectUnavailable ? requestedProject : rememberedScope
  const projectRead = allProjectRead ? undefined : project
  const accent = useProjectColor(!preview && !allProjectRead && (scopedView || view === 'settings' || requestedProject)
    ? activeProject?.prefix : undefined)
  const teamOverviewScope = projectRead ?? 'all'
  const reportsProject = project
  const historicalPermissions = view === 'settings' && params.get('section') === 'permissions'
    ? historicalProject : undefined
  const settingsProject = historicalPermissions?.prefix || activeProject?.prefix || defaultProject
  const settingsHref = settingsFragment(navigationScope && navigationScope !== 'all' ? navigationScope : null)
  const agentManagementHref = sharedProjectViewsAvailable ? projectHref('#reports?view=agent-management',
    navigationScope === 'all' ? defaultProject : navigationScope || project) : undefined
  useEffect(() => {
    if (scope && !scopePending && (activeProject || scope === 'all')) rememberScope(scope)
    else if (!scopedView && requestedProject && activeProject) rememberScope(requestedProject)
  }, [scope, scopePending, scopedView, requestedProject, activeProject])
  useEffect(() => {
    setQueueFilters(previous => previous.tag && previous.tag.project !== project
      ? { ...previous, tag: undefined }
      : previous)
  }, [project])
  const queueHeading = view === 'board' && params.get('section') === 'queue-heading'
  const linkedOwner = queueHeading && params.get('owner')
  const hideQueueRequests = view === 'board' && params.get('hide_requests') === 'true'
  const queueStates = useMemo(() => {
    const selected = new Set(new URLSearchParams(view === 'board' ? taskContext : '').getAll('state'))
    return Object.keys(states).filter(state => selected.has(state))
  }, [view, taskContext])
  const latestQueueStates = useRef(queueStates)
  useLayoutEffect(() => { latestQueueStates.current = queueStates }, [queueStates])
  const queueLinkParams = new URLSearchParams(params)
  queueLinkParams.delete('hide_requests')
  queueLinkParams.delete('state')
  queueLinkParams.delete('tag')
  queueLinkParams.delete('open_for_feedback')
  const linkedQueue = queueHeading && (linkedOwner || queueStates.length) ? queueLinkParams.toString() : null
  const fromQueue = view === 'task' && queueReturn.current?.ticket === `#${taskAnchor}`
  // Apply a new queue link before the work list loads with the previous filters.
  if (appliedQueueLink !== linkedQueue) {
    setAppliedQueueLink(linkedQueue)
    if (linkedQueue && queueReturn.current?.board !== `#${fragment}`) {
      const currentWork = params.get('current_work') === 'all'
      const unfinished = !currentWork && params.get('unfinished') === 'true'
      setQueueFilters({
        dri: linkedOwner,
        current_work: currentWork ? 'all' : undefined,
        unfinished: unfinished || undefined,
        watching: ((currentWork || unfinished) && params.get('watching') === 'true') || undefined,
      })
      if (currentWork || unfinished || queueStates.length) setQueueLayout('list')
      setWaitingLabel('')
    }
  }
  function changeQueueStates(state) {
    // Router history is written before React commits the next route. Apply
    // every toggle to the latest requested selection until it renders.
    const selected = new Set(latestQueueStates.current)
    if (state === undefined) selected.clear()
    else if (selected.has(state)) selected.delete(state)
    else selected.add(state)
    const selection = Object.keys(states).filter(status => selected.has(status))
    if (state === undefined && latestQueueStates.current.length === 0) return
    latestQueueStates.current = selection
    const query = new URLSearchParams(params)
    query.delete('state')
    for (const status of selection) query.append('state', status)
    navigate?.(query.size ? `board?${query}` : 'board', { reveal: false, allowSame: true })
  }
  function clearQueueWorkFilter() {
    const query = new URLSearchParams(params)
    for (const key of ['current_work', 'unfinished', 'watching']) query.delete(key)
    if (linkedOwner) {
      const ownerLink = new URLSearchParams(query)
      ownerLink.delete('hide_requests')
      ownerLink.delete('state')
      ownerLink.delete('open_for_feedback')
      setAppliedQueueLink(ownerLink.toString())
    }
    setQueueFilters(previous => ({ ...previous, current_work: undefined, unfinished: undefined, watching: undefined }))
    writeFilterFragment(query.size ? `board?${query}` : 'board', false)
  }
  useEffect(() => {
    if (view !== 'board' && !fromQueue) queueReturn.current = null
    if (view !== 'schedules') scheduleReturn.current = null
  }, [view, fromQueue])
  const clearHiddenRequests = () => {
    const query = new URLSearchParams(taskContext)
    query.delete('hide_requests')
    writeFilterFragment(query.size ? `${taskAnchor}?${query}` : taskAnchor, false)
  }
  const overview = useResource(
    !needsMemberSignIn && !projectUnavailable && !scopePending && (!projectsPending || view === 'activity') && ['board', 'activity', 'team-overview'].includes(view)
      ? queryPath('/overview', { ...projectFilters(projectRead), ...(view === 'team-overview' && { limit: 1 }) })
      : null,
    revision,
  )
  const integrationsParams = new URLSearchParams(view === 'integrations' ? taskContext : undefined)
  const integrationsProject = visibleProjects?.find(item => item.prefix === integrationsParams.get('project'))?.prefix
  const integrationsHref = allProjectRead ? '#integrations' : projectHref('#integrations', project)
  const integrationWorkflow = integrationsParams.get('workflow')
  const reportsScopeReady = allReports || !requestedReportsProject || Boolean(visibleProjects)
  const showAllReports = view === 'reports' && hasProjectChoices && allProjectRead
  const summarySessionBlocked = summaryView && (sessionResource.pending || sessionUnavailable)
  const reportsPending = Boolean((allReports || requestedReportsProject) && projectsPending)
  const goalsSessionPending = showGoals && !preview && !hasSession && sessionResource.pending
  const pageLoading = sessionResource.pending || (projectsPending && (scopePending || (view === 'reports' && reportsPending)))
  const reportsMode = reportsPending ? (fragment || 'reports-all')
    : reportFragment(allProjectRead ? 'all' : reportsProject,
      ['active', 'all', 'idle', 'recent', 'watching'].includes(requestedAssigneeView) ? assigneeView : undefined,
      requestedReportsProject ? null : defaultProject, hideReportRequests)
  const reportsHref = view === 'reports' ? `#${reportsMode}`
    : projectHref(`#${preferredReportsMode}`, navigationScope, { replace: true })
  const knowledgeProject = allProjectRead ? undefined : scope
  const scopedRoute = href => projectHref(href, navigationScope)
  const reportsReturn = new URLSearchParams(preferredReportsMode.split('?', 2)[1])
  const watchingReturn = reportsReturn.get('view') === 'watching' ? `#${preferredReportsMode}` : null
  const savedProfileReturn = window.history?.state?.watchingProfileReturn
  const savedWatchingReturn = savedProfileReturn?.fragment === fragment ? savedProfileReturn.href : null
  const profileReportsHref = savedWatchingReturn || watchingReturn || reportsHref
  useEffect(() => {
    if (view !== 'assignee' || !watchingReturn || savedWatchingReturn || preview) return
    // Preserve the return across reload on this profile's history entry.
    window.history.replaceState({
      ...window.history.state, watchingProfileReturn: { fragment, href: watchingReturn },
    }, '')
  }, [view, preview, fragment, watchingReturn, savedWatchingReturn])
  function startTour() {
    const taskRoute = scopedRoute('#section=queue-heading').slice(1)
    tourOrigin.current = fragment
    setTour([
      { route: fragment, target: 'reports', title: 'Reports', text: 'See who owns the current work, what needs a decision, and what was completed.' },
      { route: taskRoute, target: 'board', title: 'Tasks', text: 'Open a ticket to see its owner, current state, and next step.' },
      { route: scopedRoute('#activity').slice(1), target: 'activity', title: 'Activity', text: 'See who reported progress, asked for help, or recorded an outcome, and when.' },
      { route: scopedRoute('#stats').slice(1), target: 'stats', title: 'Stats',
        text: 'Change the time period to see ticket activity over an hour, day, or week.' },
      { route: scopedRoute('#knowledge').slice(1), target: 'knowledge', title: 'Brain',
        text: 'Find shared decisions and notes, with links back to the work they came from.' },
      { route: integrationsHref.slice(1), target: 'integrations', title: 'Integrations',
        text: 'Choose how you want to work with an agent and copy the matching setup prompt.' },
    ])
  }
  function closeTour() {
    restoreTourFocus.current = true
    writeFilterFragment(tourOrigin.current, true)
    setTour(null)
  }
  useEffect(() => {
    if (view === 'reports' && !reportsPending && !projectUnavailable && !namedReports) {
      rememberReportsMode(reportsMode)
    }
  }, [view, reportsPending, reportsMode, projectUnavailable, namedReports])
  const activeTab = goalTicket || (showWaitDependencies && view === 'reports') || ['task', 'schedules', 'resources'].includes(view) ? 'board'
    : view === 'my-activity' ? 'activity'
      : view === 'knowledge-graph' ? 'knowledge'
      : showAgentManagement && view === 'reports' ? 'agent-management'
      : ['assignee', 'team-overview'].includes(view) ? 'reports' : view
  const activeChild = activeTab === 'board' ? (goalTicket || view === 'board' || view === 'task' ? 'queue' : view === 'reports' ? 'dependencies' : view)
    : activeTab === 'reports' ? (blockers ? 'blockers' : home ? 'home' : view === 'team-overview' ? view : showGoals ? 'goals' : !preview && assigneeView === 'watching' ? 'watching' : 'summary')
      : view === 'my-activity' ? view : undefined
  const unavailableProjectView = !sharedProjectViewsAvailable && {
    dependencies: 'Dependencies', schedules: 'Schedules', resources: 'Resources', goals: !goalsAvailable && 'Goals',
  }[activeChild]
  const reportPage = !preview && ['reports', 'team-overview'].includes(view) && activeTab === 'reports' && !detailView
  const [reportNav, setReportNav] = useState(null)
  const showRequests = reportPage && verified && !projectsPending && !projectUnavailable && !scopePending && !unavailableProjectView
  const [otherRequests, setOtherRequests] = useState(0)
  const [reportsBlocked, setReportsBlocked] = useState(false)
  useLayoutEffect(() => {
    // Removing the personal preview can slide a focused heading under the sticky tabs.
    if (!reportsBlocked) return
    const frame = requestAnimationFrame(() => {
      if (document.activeElement?.id !== 'reports') return
      const tabs = document.querySelector('[data-report-tabs]')?.getBoundingClientRect()
      const title = document.activeElement.getBoundingClientRect()
      if (tabs && title.top < tabs.bottom && title.bottom > tabs.top) window.scrollBy(0, title.top - tabs.bottom - 8)
    })
    return () => cancelAnimationFrame(frame)
  }, [reportsBlocked])
  const sharedRequests = useReportPreview(projectRead, revision, showRequests, session.data?.actor?.id)
  const refresh = useCallback(() => setRevision(value => value + 1), [])
  const updateConnection = useCallback(status => {
    setConnection(previous => ({ ...previous, ...status }))
  }, [])
  const fastRefresh = view === 'reports' && !namedReports && !reportPage
  const refreshInterval = revisionInterval(reportPage ? activeChild : null, fastRefresh)
  const currentInterval = useEffectEvent(() => refreshInterval)
  useEffect(() => watchFrontendBuild(setUpdateAvailable, { interval: fastRefresh ? 5_000 : 60_000 }), [fastRefresh])
  useEffect(() => {
    if ((!hasSession && !sessionUnavailable) || preview) return
    const watcher = watchBoardRevision(confirmed => {
      // Reuse only reads started after the session snapshot. Ticket detail and
      // the Reports directory start earlier and still need their first refresh.
      if (confirmed) setInitialConfirmed(true)
      refresh()
    }, updateConnection, {
      sessionRevision: sessionResource.data?.viewer_revision,
      interval: currentInterval(),
      websocket: fastRefresh && websocket,
    })
    revisionWatcher.current = watcher
    return () => {
      revisionWatcher.current = null
      watcher.stop()
    }
  }, [hasSession, sessionUnavailable, sessionResource.data?.viewer_revision, preview, refresh, updateConnection, websocket, fastRefresh])
  useEffect(() => {
    revisionWatcher.current?.setInterval(refreshInterval)
  }, [refreshInterval])
  function retryBoard() {
    if (sessionUnavailable) sessionResource.retry()
    revisionWatcher.current?.retry()
  }
  function chooseTimeZone(preference) {
    setTimeZonePreference(preference)
    saveTimeZonePreference(preference)
  }
  const assigneeResource = useResource(view === 'assignee' && !projectUnavailable && !scopePending
    ? queryPath('/assignee', { owner, ...projectFilters(projectRead) }) : null, revision)
  const statsProject = scope === 'all' ? undefined : scope
  const statsResource = useStatsResource(view === 'stats' && !projectUnavailable && !scopePending
    ? queryPath('/stats', { period: statsPeriod, project: statsProject, readings: 'summary' }) : null, contentRevision, sessionResource.pending)
  const assignee = assigneeResource.data
  const assigneeSection = params.get('section')
  const assigneeSections = assignee ? assigneeReportSections(assignee, {
    section: assigneeSection, allProjects: allProjectRead,
  }) : []
  const showTeamSections = view === 'team-overview' && !projectUnavailable
  const showAssigneeSections = view === 'assignee' && assigneeSections.length > 0
  useLayoutEffect(() => {
    const header = appHeader.current
    if (!header) return
    const style = document.documentElement.style
    function reserveHeaderSpace() {
      style.setProperty('--app-header-height', `${header.getBoundingClientRect().height}px`)
    }
    reserveHeaderSpace()
    const resize = new ResizeObserver(reserveHeaderSpace)
    resize.observe(header, { box: 'border-box' })
    return () => {
      resize.disconnect()
      style.removeProperty('--app-header-height')
    }
  }, [needsMemberSignIn, showTeamSections, showAssigneeSections])
  const statsProjects = statsProjectOptions(visibleProjects, statsResource.data?.runtime_timeline)
  const pickerProjects = view === 'assignee'
    ? visibleProjects?.filter(item => assignee?.profile?.kind === 'agent' && assignee.projects?.includes(item.prefix))
    : view === 'stats' ? statsProjects : visibleProjects
  const showProjectPicker = !detailView && pickerProjects?.length >= (view === 'stats' ? 1 : 2) && (
    ['reports', 'board', 'activity', 'team-overview', 'knowledge', 'stats', 'assignee', 'resources'].includes(view)
    || (view === 'schedules' && !scheduleId && !scheduleTicket)
    || (view === 'notifications' && !logFilters)
    || (view === 'my-activity' && isAgent)
  )
  const projectPicker = showProjectPicker && (
    <ProjectPicker projects={pickerProjects} value={allProjectRead ? 'all' : project} allProjects={supportsAllProjects}
      onChange={value => {
        if (view === 'board') setQueueFilters(previous => ({ ...previous, tag: undefined }))
        if (view === 'assignee') {
          navigate(ownerHref(owner, undefined, value))
          return
        }
        const queueScopeParams = view === 'board' ? new URLSearchParams(taskContext) : null
        queueScopeParams?.delete('tag')
        const route = queueScopeParams ? (queueScopeParams.size ? `#board?${queueScopeParams}` : '#board')
          : view === 'knowledge' ? knowledgeListHref(knowledgeFilters.get('q'), { order: knowledgeOrder })
          : fragment ? `#${fragment}` : !preview ? firstTab[2] : '#reports-all'
        navigate(view === 'schedules'
          ? schedulesHref(value === 'all' ? undefined : value, value === 'all')
          : projectHref(route, value, { replace: true }))
      }} />
  )
  const restorePickerFocus = useRef(false)
  const [phone, setPhone] = useState(() => globalThis.matchMedia?.('(max-width: 40rem)').matches)
  useEffect(() => {
    const media = window.matchMedia('(max-width: 40rem)')
    const sync = () => {
      // A pinned picker changes parents at the phone breakpoint, just as it does on scroll.
      restorePickerFocus.current = document.activeElement?.matches(projectPickerTrigger)
      setPhone(media.matches)
    }
    media.addEventListener('change', sync)
    return () => media.removeEventListener('change', sync)
  }, [])
  const scopeSlot = useRef(null)
  const [promoted, setPromoted] = useState(false)
  const promotePicker = activeTab === 'reports' && !preview && !detailView
    && Boolean(projectPicker) && !unavailableProjectView && !scopePending && !projectUnavailable
  useLayoutEffect(() => {
    const slot = scopeSlot.current
    if (!promotePicker || !slot) {
      setPromoted(false)
      return
    }
    function update() {
      if (document.querySelector('.project-switcher :popover-open')) return
      const next = slot.getBoundingClientRect().bottom <= appHeader.current.getBoundingClientRect().bottom
      if (next === promoted) return
      restorePickerFocus.current = document.activeElement?.matches(projectPickerTrigger)
      setPromoted(next)
    }
    const resize = new ResizeObserver(update)
    resize.observe(slot)
    resize.observe(appHeader.current)
    update()
    window.addEventListener('scroll', update, { passive: true })
    slot.ownerDocument.addEventListener('toggle', update, true)
    return () => {
      resize.disconnect()
      window.removeEventListener('scroll', update)
      slot.ownerDocument.removeEventListener('toggle', update, true)
    }
  }, [promotePicker, activeChild, promoted])
  useLayoutEffect(() => {
    if (restorePickerFocus.current && promotePicker) {
      document.querySelector(projectPickerTrigger)?.focus({ preventScroll: true })
    }
    restorePickerFocus.current = false
  }, [phone, promoted, promotePicker])
  const headerPicker = phone && promotePicker && promoted
  const scopeBar = projectPicker && !unavailableProjectView && (
    <div className="project-scope-bar" data-section={activeTab}>
      {projectPicker}
    </div>
  )
  const sectionViews = !detailView && <BoardSectionViews reportTabs={preview ? undefined : reportTabs}
    current={activeTab} child={activeChild} reportsHref={reportsHref} projectScope={navigationScope}
    project={project} defaultProject={defaultProject} sharedProjectViewsAvailable={sharedProjectViewsAvailable}
    goalsAvailable={goalsAvailable} />
  const agentNavigation = showAssigneeSections && assignee.profile?.kind === 'agent'
  const assigneeIndex = showAssigneeSections && <SectionIndex key={`${scope || project}:${owner}`} sections={assigneeSections}
    label={`${profileName(owner, assignee.profile)}’s work sections`} revealActive={agentNavigation}
    hrefFor={id => ownerHref(owner, id, allProjectRead ? 'all' : projectRead)} />
  if (needsMemberSignIn) {
    return <>
      <main aria-label="Taskboard content">
        <div className="main-content">
          <h1 className="site-sign-in-name">{branding.name}</h1>
          <CompactSiteCredit credit={branding.credit} />
          <a href={login}>{signInProvider === 'oidc' ? 'Sign in with OpenID Connect' : 'Sign in'}</a>
        </div>
      </main>
      <SiteCreditFooter credit={branding.credit} />
    </>
  }
  return (
    <BoardOutageContext.Provider value={boardUnavailable}><TimeZoneContext.Provider value={timeZoneFormatters}><AnswerCelebrationsProvider><InboxPreviewEnabled.Provider value={canWatch}>
      <header ref={appHeader} className={view === 'board' ? 'app-header tasks-header' : 'app-header'}>
        {!preview && !boardUnavailable && <PageRefreshAnnouncement loading={pageLoading} checking={connection.checking} />}
        <div className="masthead">
          <BoardBrand href={!preview ? scopedRoute(firstTab[2]) : reportsHref} branding={branding} />
          {headerPicker && <div className="header-project">{projectPicker}</div>}
          <BoardViews current={activeTab} child={activeChild} reportsHref={!preview ? scopedRoute(firstTab[2]) : reportsHref} projectScope={navigationScope}
            showNotifications={verified || session.data?.sign_in_available} />
          <TaskSearch query={search} fragment={fragment} typed={!preview}
            type={resultType} project={globalSearch || view === 'knowledge' ? scope : undefined} {...activitySearch} />
          <div className={preview ? 'account account-with-tour' : 'account'}>
            {preview && <>
              {demoTour.toggle}
              <a className="board-repository" href="https://github.com/skyzh/taskboard" aria-label="Taskboard on GitHub"><span aria-hidden="true" /></a>
            </>}
            {!preview && updateAvailable && <FrontendReloadButton />}
            {hasSession && !preview && !boardUnavailable && <BoardUpdateIndicator connection={connection} state={syncState} />}
            {sessionUnavailable && !hasSession ? <ReadPlaceholder label="Account" compact />
              : <Profile session={session} fragment={`#${fragment}`} theme={theme} settingsHref={settingsHref}
              integrationsHref={integrationsHref} agentManagementHref={agentManagementHref} agentManagementActive={activeTab === 'agent-management'}
              freshness={hasSession && !preview && <BoardFreshness connection={connection} state={syncState} />} preview={preview} />}
          </div>
        </div>
        {hasSession && !preview && !boardUnavailable && <div
          className={connection.stale ? 'appbar-connection' : 'visually-hidden'} role="status">
          {connectionStatus(connection)}
        </div>}
        {demoTour.panel}
        {preview && showTeamSections && <TeamSectionIndex key={teamOverviewScope} counts={overview.data?.counts}
          scope={navigationScope} headingsReady={!scopePending && !projectsPending} />}
        {!agentNavigation && assigneeIndex}
        {tourStep && <BoardTour step={tourStep} index={tourIndex} total={tour.length}
          onMove={index => writeFilterFragment(tour[index].route, false)} onClose={closeTour} />}
      </header>
      <main ref={main} tabIndex={0} aria-label="Taskboard content" data-reload-blocked={boardUnavailable || undefined}>
        <div className="main-content">
          {boardUnavailable && <BoardOutage checking={connection.checking || (sessionUnavailable && sessionResource.pending)}
            onRetry={retryBoard} />}
          {projectUnavailable ? <section aria-label="Project">
            <p className="section-message" role="status">Project unavailable.</p>
            <BoardLink href={projectHref(`#${fragment}`, supportsAllProjects ? 'all' : defaultProject, { replace: true })}>
              {supportsAllProjects ? 'All projects' : 'Open the default project'}
            </BoardLink>
          </section> : scopePending ? <ResourceStatus
            resource={lookupPending ? projectLookup : sessionResource.pending ? sessionResource : projectList}
            label={lookupPending ? 'project' : 'projects'} /> : <>
          {(!preview || agentNavigation) && activeTab === 'reports' && !detailView ? <>
            {scopeBar && <div className="report-project-slot" ref={scopeSlot}>
              {!promoted && scopeBar}
            </div>}
            <ReportNavigation onMount={setReportNav} sections={showTeamSections} inline={agentNavigation}
              picker={!phone && promoted && scopeBar}>
              {sectionViews}
              {agentNavigation && assigneeIndex}
              {showTeamSections && <TeamSectionIndex key={teamOverviewScope} counts={overview.data?.counts}
                scope={navigationScope} headingsReady={!scopePending && !projectsPending} />}
            </ReportNavigation>
          </> : <>{scopeBar}{sectionViews}</>}
          {showRequests && !reportsBlocked && <ReportRequests viewer={session.data.actor.id} showAskPreview={showAskPreview} previewLimit={previewLimit} key={'requests:' + teamOverviewScope + ':' + session.data.actor.id}
            page={sharedRequests} elsewhere={otherRequests} project={projectRead} revision={revision} teamAsks={session.data.capabilities?.team_asks === true} />}
          {view === 'reports' && !namedReports && assigneeView !== 'watching' && showWelcomeBanner && (hasSession || !boardUnavailable) && (
            <aside className="reports-welcome" aria-labelledby="reports-welcome-title" tabIndex={-1}>
              <div>
                <h2 id="reports-welcome-title">
                  Give every agent the context to keep going with{' '}
                  <span className="reports-welcome-brand">Taskboard<BoardMark /></span>
                </h2>
                <p>Start with an agent session you already use. Keep work, decisions, and reusable knowledge on one board.</p>
                <div className="reports-welcome-actions">
                  {!preview && reportsScopeReady && <BoardLink className="reports-welcome-primary" href={integrationsHref}>Onboard your agent</BoardLink>}
                  <button type="button" ref={tourTrigger}
                    className={`reports-tour-trigger${preview ? ' reports-welcome-primary' : ''}`} disabled={projectsPending || Boolean(tourStep)}
                    onClick={preview ? demoTour.start : startTour}>Take the tour</button>
                  {preview ? <a href={taskboardSetupUrl}>Setup Your Own</a> : <a href={demoUrl} target="_blank" rel="noreferrer"
                    aria-label="See the demo (opens the public example in a new tab)">
                    See the demo <ArrowUpRight size={16} aria-hidden="true" />
                  </a>}
                </div>
                <section className="reports-welcome-workflows">
                  <h3>How it works</h3>
                  <div className="reports-welcome-steps">
                    {[
                      {
                        heading: 'With your own session', workflow: 'task-session', label: 'task sessions',
                        text: 'Save what your agent tried and what comes next on a ticket. Link reusable guidance so another agent can pick up where you left off. Reports gives you one place to see what all your connected sessions are doing.',
                      },
                      {
                        heading: 'With a watcher', workflow: 'automated-handoff', label: 'automated handoffs',
                        text: 'When a ticket is ready, a configured watcher can notify a session you already have open or start one for an approved workflow.',
                      },
                      {
                        heading: 'With a team of agents', workflow: 'raft-dri', label: 'Team DRI',
                        text: 'Give each agent its own queue and sign in with Raft or a Taskboard credential. Configure a watcher if agents need to pick up requests automatically. Answer their questions in Inbox.',
                      },
                    ].map(({ heading, workflow, label, text }) => (
                      <div key={workflow}>
                        <h4>{heading}</h4>
                        <p>
                          {text}
                          {!preview && reportsScopeReady && <> <BoardLink className="reports-welcome-configure"
                            href={projectHref(`#integrations?workflow=${workflow}`, allProjectRead ? null : project)}
                            aria-label={`Configure this way for ${label}`}>
                            Configure this way <ArrowUpRight size={14} aria-hidden="true" />
                          </BoardLink></>}
                        </p>
                      </div>
                    ))}
                  </div>
                </section>
                <div className="reports-welcome-goals">
                  <h3>Goals</h3>
                  <p>Once your workflow is set up, ask an agent to pursue a goal over days or weeks. It can pick up across sessions,
                    collect evidence, run experiments, create tickets, and link related work. Schedule daily reviews and have the
                    agent share progress reports along the way.</p>
                </div>
              </div>
              <button type="button" className="reports-welcome-dismiss" aria-label="Dismiss welcome banner" onClick={() => {
                main.current?.focus({ preventScroll: true })
                chooseWelcomeBanner(false)
              }}><X size={18} aria-hidden="true" /></button>
            </aside>
          )}
          {unavailableProjectView && <>
            <div className="page-heading"><h1>{unavailableProjectView}</h1></div>
            {!preview && (sessionResource.pending || sessionResource.error)
              ? <ResourceStatus resource={sessionResource} label="your session" />
              : <p className="section-message" role="status">This view is available on shared boards.</p>}
          </>}
          {view === 'reports' && !unavailableProjectView && (reportsPending || goalsSessionPending || summarySessionBlocked
            ? <section className={namedReports ? 'reports' : 'reports reports-summary'} aria-labelledby="reports">
              <ReportsHeading headingId="reports" />
              <ResourceStatus resource={sessionResource.pending || summarySessionBlocked ? sessionResource : projectList} label="Reports" />
            </section>
            : blockers ? <Blockers key={teamOverviewScope} project={projectRead} revision={revision} />
            : home ? <ReportTasks key={teamOverviewScope} project={projectRead} revision={revision}
                traceConfig={verified && !preview ? session.data?.ongoing_trace : undefined} />
            : showWaitDependencies
              ? <WaitDependencies key={`${teamOverviewScope}:${session.data?.actor?.id || ''}`} project={projectRead} revision={revision} />
              : showAgentManagement
              ? <AgentManagement key={`${project}:${sessionResource.data?.actor?.id || ''}`} project={project} revision={revision} signedIn={verified}
                sharedRead={sharedProjectViewsAvailable}
                selectedAgent={reportsParams.get('agent')}
                canViewInbox={sessionResource.data?.actor?.kind === 'human'} />
              : showGoals ? <Goals query={reportsParams.get('goal_q')} health={reportsParams.get('health')} key={session.data?.actor?.id} project={projectRead} projects={visibleProjects}
                goalId={goalKey} legacy={legacyGoal} ticket={goalTicket} agent={goalAgent} from={goalSummaryView} watchingOnly={reportsParams.get('watching') !== 'false'} revision={revision}
                status={reportsParams.get('status')} sort={reportsParams.get('sort')} detailContext={taskContext} signedIn={verified && !preview}
                onFilter={href => writeFilterFragment(href.slice(1), false)} />
              : <>
                <Reports rosterPages={rosterPages} showAskPreview={showAskPreview} previewLimit={previewLimit} navigation={activeChild === 'summary' ? reportNav : null} team={reportPage} onAccessBlocked={setReportsBlocked} onOtherRequests={setOtherRequests} sharedRequests={showRequests ? sharedRequests : undefined} revision={contentRevision} project={projectsPending ? undefined : project}
                controls={reportControls} assigneeView={assigneeView}
                onAssigneeViewChange={value => writeFilterFragment(
                  reportFragment(allProjectRead ? 'all' : project, value, requestedReportsProject ? null : defaultProject, hideReportRequests),
                  false,
                )}
                hideRequests={hideReportRequests} onClearHiddenRequests={clearHiddenRequests}
                projects={showAllReports ? visibleProjects : undefined} viewer={verified ? session.data.actor : null}
                teamAsks={!preview && session.data?.capabilities?.team_asks === true}
                presenceScope={preview ? undefined : scope} /></>)}
          {view === 'stats' && <Stats revision={revision} period={statsPeriod} project={statsProject}
            statsResource={statsResource} usageViewer={verified && !preview ? session.data.actor.id : null} />}
          {view === 'settings' && <Settings previewLimit={previewLimit} choosePreviewLimit={choosePreviewLimit} session={session} theme={theme} accent={accent} timeZonePreference={timeZonePreference}
            chooseTimeZone={chooseTimeZone} showWelcomeBanner={showWelcomeBanner} chooseWelcomeBanner={chooseWelcomeBanner}
            onProfileSaved={actor => { setSavedActor(actor); refresh() }}
            askPreview={askPreview} project={visibleProjects ? settingsProject : undefined} fragment={`#${fragment}`}
            projects={visibleProjects} projectDirectory={projectList} historicalPermissions={historicalPermissions}
            revision={revision} onProjectCreated={refresh}
            onPermissionProjectChange={value => {
              writeFilterFragment(settingsFragment(value, 'permissions').slice(1), true)
            }} />}
          {view === 'about' && <About revision={revision} />}
          {view === 'integrations' && <Integrations session={session} project={integrationsProject}
            projects={visibleProjects} revision={revision}
            onProjectChange={value => {
              const query = new URLSearchParams(integrationsParams)
              if (value) query.set('project', value)
              else query.delete('project')
              writeFilterFragment(query.size ? `integrations?${query}` : 'integrations', true)
            }}
            workflowId={integrationWorkflow} challenge={integrationsParams.get('cli')} preview={preview} />}
          {view === 'knowledge-graph' && <GlobalKnowledgeGraphPage project={knowledgeProject}
            projects={visibleProjects} entry={params.get('entry') || ''} revision={revision}
            readable={!preview && (verified || publicKnowledge)} session={session} login={login} />}
          {view === 'knowledge' && <Knowledge key={session.data?.actor?.id}
            session={session} verified={verified} publicRead={publicKnowledge} revision={revision}
            projects={visibleProjects} preview={preview}
            onChanged={refresh} RecordTools={KnowledgeRecordTools}
            search={knowledgeFilters.get('q') || ''} order={knowledgeOrder} areaOrder={knowledgeAreaOrder} project={knowledgeProject}
            entry={knowledgeFilters.get('entry')} ticket={knowledgeFilters.get('ticket')} history={knowledgeFilters.get('history')}
            fullView={knowledgeFilters.get('view') === 'full'}
            onFullViewChange={(enabled, replace = false) => {
              const filters = new URLSearchParams(knowledgeFilters)
              if (enabled) filters.set('view', 'full')
              else filters.delete('view')
              writeFilterFragment(`knowledge?${filters}`, replace)
            }}
            onOrder={value => writeFilterFragment(knowledgeListHref(knowledgeFilters.get('q'),
              { order: value, project: knowledgeProject }).slice(1), false)}
            onAreaOrder={value => {
              const filters = new URLSearchParams(knowledgeFilters)
              if (value) filters.set('area-order', value)
              else filters.delete('area-order')
              writeFilterFragment(`knowledge?${filters}`, false)
            }} />}
          {view === 'personal-codex' && <PersonalCodex key={session.data?.actor?.id} session={session}
            reportsHref={reportsHref} />}
          {view === 'search' && (globalSearch
            ? <SearchResults viewerId={session.data?.actor?.id} query={search} type={resultType} project={scope}
                projects={visibleProjects} {...activitySearch} />
            : <LegacySearchResults query={search} />)}
          {view === 'assignee' && <AssigneePage key={`${scope || project}:${owner}`} owner={owner} section={assigneeSection}
            revision={revision} project={projectRead} allProjects={allProjectRead} projects={visibleProjects}
            profileResource={assigneeResource} reportSections={assigneeSections}
            reportsHref={profileReportsHref}
            viewer={verified ? session.data.actor : null} portalReader={portalReader} onWatchChanged={refresh} />}
          {view === 'notifications' && <Notifications session={session} verified={verified} revision={questionRevision}
            onChanged={refresh} fragment={fragment} project={projectRead} projects={visibleProjects} />}
          {view === 'activity' && <WorkLog requested={linkedEvent} revision={revision} ownerProfiles={overview.data?.owner_profiles}
            fragment={fragment} project={projectRead} onFiltersChange={writeFilterFragment} />}
          {view === 'my-activity' && (isAgent
            ? <MyActivity revision={revision} project={projectRead} />
            : <p className="section-message">My activity is available to signed-in agents.</p>)}
          {view === 'not-found' && <section className="page-heading">
            <h1>Page unavailable</h1><BoardLink href="#reports-all">Open Reports</BoardLink>
          </section>}
          {view === 'schedules' && sharedProjectViewsAvailable && <Schedules key={JSON.stringify([session.data?.actor?.id, scheduleId, scheduleTicket])}
            id={scheduleId} ticket={scheduleTicket} project={project} projects={visibleProjects} requestedProject={scheduleProject}
            allProjects={allProjectRead} revision={revision} onChanged={refresh} scheduleReturn={scheduleReturn} />}
          {view === 'resources' && sharedProjectViewsAvailable && <Resources key={JSON.stringify([session.data?.actor?.id, project])}
            project={project} revision={revision} projectsPending={projectsPending} />}
          {view === 'board' && (
            <>
              <section id="board" className="page-heading tasks-heading"><h1 id="queue-heading">Queue</h1></section>
              <WorkQueue revision={revision} overview={overview.data} filters={queueFilters} setFilters={setQueueFilters}
                listStates={queueStates} onListStatesChange={changeQueueStates} onClearWorkFilter={clearQueueWorkFilter}
                hideRequests={hideQueueRequests} onClearHiddenRequests={clearHiddenRequests}
                waitingLabel={waitingLabel} setWaitingLabel={setWaitingLabel}
                allProjects={allProjectRead}
                project={projectsPending && !requestedProject ? undefined : project}
                layout={queueLayout} setLayout={setQueueLayout} phoneColumn={phoneColumn} setPhoneColumn={setPhoneColumn}
                kanbanNavigation={kanbanNavigation} listNavigation={listNavigation} queueReturn={queueReturn} fragment={fragment} />
            </>
          )}
          {view === 'task' && <TaskDetail key={selected} id={selected} revision={revision} questionRevision={questionRevision} session={session}
            preferredProject={defaultProject} returnHref={fromQueue ? queueReturn.current.board : undefined}
            allProjects={allProjectRead} detailProject={recordScope ? projectRead : undefined}
            fromSearch={fromSearch} history={recordHistory} progression={progression} detailContext={taskContext}
            decisionProject={decisionProject}
            attentionRequest={attentionRequest} decisionRequest={decisionRequest} onChanged={refresh} preview={preview} />}
          {view === 'team-overview' && (
            <>
              <div className={preview ? 'page-heading' : 'visually-hidden'}><h1 id="team-overview">{!preview ? 'Tasks' : 'Team overview'}</h1></div>
              <React.Fragment key={teamOverviewScope}>
                {oldBriefing && <TeamBriefing mode="home" enabled={!projectsPending} revision={revision} project={projectRead} projects={visibleProjects} />}
                <TeamTicketSections revision={revision} project={project}
                  allProjects={allProjectRead} projects={visibleProjects} enabled={!projectsPending} />
                <Outcomes revision={revision} project={project} allProjects={allProjectRead} enabled={!projectsPending} />
              </React.Fragment>
            </>
          )}
          {activeTab === 'reports' && !projectsPending && !projectUnavailable && !unavailableProjectView &&
            <ReportFooter project={projectRead} projects={visibleProjects} revision={revision} />}
          </>}
        </div>
      </main>
      {previewNotice && <footer className="site-credit-footer">{previewNotice}</footer>}
      <SiteCreditFooter credit={branding.credit} />
    </InboxPreviewEnabled.Provider></AnswerCelebrationsProvider></TimeZoneContext.Provider></BoardOutageContext.Provider>
  )
}
