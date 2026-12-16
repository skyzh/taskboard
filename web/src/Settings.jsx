import { ReportingLines } from './ReportingLines.jsx'
import { previewLimits, defaultPreviewLimit } from './reportPreview.js'
import Dropdown from './Dropdown.jsx'
import React, { useContext, useId } from 'react'
import { useAnswerCelebrations } from './AnswerCelebrations.jsx'
import AskDestinationSettings from './AskDestinationSettings.jsx'
import { NavigationLabel, NavigationLink, useBoardLocation } from './BoardNavigation.jsx'
import DiagnosticsSettings from './DiagnosticsSettings.jsx'
import BrowserPush from './BrowserPush.jsx'
import CodexUsage, { useCodexUsage } from './CodexUsage.jsx'
import FieldGuidanceSettings, { AgentPromptSettings } from './FieldGuidanceSettings.jsx'
import { ProfileForm, ProfileSignIn } from './Profile.jsx'
import AdvancedSettings from './AdvancedSettings.jsx'
import ProjectSettings from './ProjectSettings.jsx'
import PermissionSettings from './PermissionSettings.jsx'
import StampIntegration from './StampIntegration.jsx'
import BoardWatcherSettings from './BoardWatcherSettings.jsx'
import WatcherSettings from './WatcherSettings.jsx'
import { PageRefreshRegistration } from './readFeedback.js'
import { ResourceStatus } from './shared.jsx'
import { projectColors } from './theme.js'
import { browserTimeZone, timeZones } from './timeZone.js'

const themeChoices = [
  { value: 'day', label: 'Day' },
  { value: 'night', label: 'Night' },
  { value: '', label: 'Auto' },
]

export function AppearanceSettings({ theme, accent, projects, onProjectChange, timeZonePreference, chooseTimeZone, children }) {
  const browserZoneId = useId()
  const usesBrowserZone = !timeZonePreference
  return (
    <section className="panel settings-panel" aria-labelledby="appearance-heading">
      <h2 id="appearance-heading">Appearance</h2>
      <fieldset className="settings-preference theme-preference">
        <legend>Color theme</legend>
        <div className="theme-choices">
          {themeChoices.map(({ value, label }) => (
            <label key={value}>
              <input type="radio" name="color-theme" value={value} checked={theme.preference === value}
                onChange={event => theme.chooseTheme(event.currentTarget.value)} />
              {label}
            </label>
          ))}
        </div>
      </fieldset>
      {accent && <fieldset className="settings-preference theme-preference">
        <legend>Project color</legend>
        {projects.length > 1
          ? <Dropdown label="Project for color" value={accent.project} onChange={onProjectChange}
            options={projects.map(item => [item.prefix, item.title])} />
          : <span>{projects[0].title}</span>}
        <Dropdown label="Project color" value={accent.color} onChange={accent.choose}
          options={projectColors.map(([value, label]) => [value, label,
            <span className="project-color-choice" data-accent={value}>{label}</span>,
          ])} />
        <p className="settings-browser-zone">Applies to this project in this browser only.</p>
      </fieldset>}
      <div className="settings-preference">Display time zone
        <Dropdown label="Display time zone" value={timeZonePreference ?? ''} onChange={chooseTimeZone}
          describedBy={usesBrowserZone ? browserZoneId : undefined}
          options={[['', 'Browser time zone'], ...timeZones.map(zone => [zone, zone])]} />
      </div>
      {usesBrowserZone && <p className="settings-browser-zone" id={browserZoneId}>{browserTimeZone}</p>}
      {children}
    </section>
  )
}

const headingSections = {
  'appearance-heading': 'appearance',
  'profile-heading': 'profile',
  'project-settings': 'projects',
  'stamp-reviews-heading': 'stamp-reviews',
  'writing-guidance-heading': 'writing-guidance',
  'advanced-settings-heading': 'advanced-settings',
  'ask-destination-heading': 'agent-decisions',
  'codex-usage-heading': 'codex-usage',
}

export default function Settings(props) {
  const actor = props.session.data?.actor
  return <SettingsContent key={actor?.id ?? actor?.kind} {...props} />
}

function SettingsContent({
  previewLimit = defaultPreviewLimit, choosePreviewLimit, blockerView, chooseBlockerView, session, theme, accent, timeZonePreference, chooseTimeZone, showWelcomeBanner, chooseWelcomeBanner,
  onProfileSaved, project, projects, projectDirectory, historicalPermissions,
  inboxPreview, askPreview, highlights, revision, onProjectCreated, onPermissionProjectChange, fragment = '#settings',
}) {
  const celebrations = useAnswerCelebrations()
  const trackRefresh = useContext(PageRefreshRegistration)
  const board = useBoardLocation()
  const actor = session.data?.actor
  const human = actor?.kind === 'human'
  const canEdit = actor?.kind === 'agent' || human
  const params = new URLSearchParams(fragment.split('?')[1])
  const prompt = params.get('prompt')
  const target = params.get('section') || board?.location.hash.slice(1) || (prompt && 'agent-prompts')
  const requested = Object.hasOwn(headingSections, target) ? headingSections[target] : target
  const codexUsage = useCodexUsage(human, requested === 'codex-usage')
  const stampProjects = canEdit && params.get('scope') !== 'all'
    ? (projects || []).filter(item => item.can_manage_stamp_reviews === true) : []
  const stampProject = stampProjects.find(item => item.prefix === params.get('project'))?.prefix || ''
  const sections = [
    ['appearance', 'Appearance',
      <AppearanceSettings theme={theme} accent={accent} projects={projects}
        onProjectChange={value => navigateSection('appearance', value)} timeZonePreference={timeZonePreference} chooseTimeZone={chooseTimeZone}>
        {!session.pending && <label className="settings-preference">Items per Reports preview
          <select value={previewLimit} onChange={event => choosePreviewLimit(Number(event.target.value))}>
            {previewLimits.map(limit => <option key={limit} value={limit}>{limit}</option>)}
          </select>
        </label>}
        {canEdit && <label className="settings-preference">Blockers view
          <select value={blockerView} onChange={event => chooseBlockerView(event.target.value)}>
            <option value="impact">Impact map</option>
            <option value="wait">Wait time</option>
          </select>
        </label>}
        <label className="settings-preference settings-welcome-banner">
          <input type="checkbox" checked={showWelcomeBanner}
            onChange={event => chooseWelcomeBanner(event.currentTarget.checked)} />
          Show welcome banner on Reports
        </label>
        <label className="settings-preference settings-welcome-banner">
          <input type="checkbox" checked={celebrations.enabled}
            onChange={event => celebrations.choose(event.currentTarget.checked)} />
          Answer celebrations
        </label>
      </AppearanceSettings>],
    highlights && ['options', 'Options',
      <section className="panel settings-panel personal-options" aria-labelledby="options-heading">
        <h2 id="options-heading">Options</h2>
        <p>These choices apply to you in this browser.</p>
        {!session.pending && <label className="settings-preference settings-welcome-banner">
          <input type="checkbox" checked={highlights.enabled}
            onChange={event => highlights.choose(event.currentTarget.checked)} />
          Show Highlights in Reports
        </label>}
        {canEdit && inboxPreview && <label className="settings-preference settings-welcome-banner">
          <input type="checkbox" checked={inboxPreview.enabled}
            onChange={event => inboxPreview.choose(event.currentTarget.checked)} />
          Preview upcoming Asks and FYIs in Inbox
        </label>}
        {canEdit && askPreview && <label className="settings-preference settings-welcome-banner">
          <input type="checkbox" checked={askPreview.enabled}
            onChange={event => askPreview.choose(event.currentTarget.checked)} />
          Show Ask content below titles in Needs you
        </label>}
      </section>],
    (canEdit || session.pending || session.error || session.data?.sign_in_available) && ['profile', 'Profile',
      <section className="panel settings-panel" aria-labelledby="profile-heading">
        <h2 id="profile-heading">Profile</h2>
        {canEdit ? <ProfileForm actor={actor} onSaved={onProfileSaved} /> : <>
          {session.error?.status !== 401 && <ResourceStatus resource={session} label="your session" />}
          <ProfileSignIn session={session} fragment={fragment} />
        </>}
      </section>],
    (canEdit || actor?.kind === 'portal') && ['projects', 'Projects',
      <ProjectSettings active={requested === 'projects'} activeProjects={projectDirectory}
        canEdit={canEdit} revision={revision} onProjectCreated={onProjectCreated} />],
    canEdit && ['permissions', 'Permissions',
      <PermissionSettings actor={actor} project={project}
        projects={historicalPermissions ? [...projects, historicalPermissions] : projects} revision={revision}
        active={requested === 'permissions'} onProjectChange={onPermissionProjectChange} onChanged={onProjectCreated} />],
    canEdit && ['reporting-lines', 'Reporting lines', requested === 'reporting-lines' &&
      <ReportingLines projects={projects} selected={params.get('project')} revision={revision}
        onChange={value => navigateSection('reporting-lines', value)} />],
    canEdit && ['watcher-settings', 'Watcher settings', <>
      <WatcherSettings key={project} project={project} projects={projects} revision={revision}
        active={requested === 'watcher-settings'} onProjectChange={value => navigateSection('watcher-settings', value)} />
      {human && <BoardWatcherSettings active={requested === 'watcher-settings'} revision={revision} />}
    </>],
    human && project && projects?.some(item => item.prefix === project) && ['self-diagnostics', 'Self-diagnostics',
      requested === 'self-diagnostics' && <DiagnosticsSettings key={project} project={project} projects={projects}
        revision={revision} onProjectChange={value => navigateSection('self-diagnostics', value)} />],
    stampProjects.length > 0 && ['stamp-reviews', 'Stamp reviews', requested === 'stamp-reviews' &&
      <section className="panel settings-panel" aria-labelledby="stamp-reviews-heading">
        <h2 id="stamp-reviews-heading" tabIndex={-1}>Stamp reviews</h2>
        <div className="settings-preference">Project for Stamp reviews
          <Dropdown label="Project for Stamp reviews" value={stampProject} onChange={value => navigateSection('stamp-reviews', value)}
            options={[['', 'Choose a project'], ...stampProjects.map(item => [item.prefix, item.title])]} />
        </div>
        {stampProject && <StampIntegration key={stampProject} project={stampProject} revision={revision} />}
      </section>],
    canEdit && project && ['agent-prompts', 'Agent prompts',
      <AgentPromptSettings key={`${project}:${prompt}`} project={project} projects={projects} revision={revision}
        initialPrompt={prompt} active={requested === 'agent-prompts'} />],
    canEdit && project && ['writing-guidance', 'Writing guidance',
      <FieldGuidanceSettings project={project} projects={projects} revision={revision} />],
    canEdit && project && ['advanced-settings', 'Advanced Settings',
      <AdvancedSettings key={project} project={project} projects={projects} revision={revision}
        active={requested === 'advanced-settings'} onProjectChange={value => navigateSection('advanced-settings', value)} />],
    human && ['agent-decisions', 'Incoming agent decisions',
      <AskDestinationSettings key={project} project={project} revision={revision} />],
    human && ['inbox', 'Inbox',
      <section className="panel settings-panel" aria-labelledby="inbox-settings-heading">
        <h2 id="inbox-settings-heading">Inbox</h2>
        <BrowserPush />
      </section>],
    codexUsage && ['codex-usage', 'Codex quota and credits', <CodexUsage usage={codexUsage} />],
  ].filter(Boolean)
  const active = sections.some(([id]) => id === requested) ? requested : 'appearance'

  function sectionHref(id, selectedProject) {
    const query = new URLSearchParams(params)
    query.set('section', id)
    if (selectedProject) query.set('project', selectedProject)
    else if (selectedProject === '') query.delete('project')
    return `#settings?${query}`
  }

  function navigateSection(id, selectedProject) {
    const href = sectionHref(id, selectedProject)
    if (board) board.navigate(href, { reveal: false })
    else window.location.hash = href
  }

  return (
    <section className="settings" aria-labelledby="settings">
      <div className="page-heading"><h1 id="settings">Settings</h1></div>
      <div className="settings-layout">
        <nav className="settings-navigation" aria-label="Settings sections">
          <ul>{sections.map(([id, label]) => (
            <li key={id}><NavigationLink href={sectionHref(id)} aria-current={active === id ? 'page' : undefined}
              {...(board && { state: { reveal: false } })}><NavigationLabel>{label}</NavigationLabel></NavigationLink></li>
          ))}</ul>
        </nav>
        <div className="settings-section-picker">Settings section
          <Dropdown label="Settings section" value={active} onChange={navigateSection}
            options={sections.map(([id, label]) => [id, label])} />
        </div>
        <div className="settings-panels">
          {sections.map(([id, , panel]) => <PageRefreshRegistration.Provider key={id} value={id === active ? trackRefresh : null}>
            <div hidden={id !== active}>{panel}</div>
          </PageRefreshRegistration.Provider>)}
        </div>
      </div>
    </section>
  )
}
