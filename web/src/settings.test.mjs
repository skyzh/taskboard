import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { runInNewContext } from 'node:vm'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { effectiveTheme, projectColor, projectColors } from './theme.js'
import { browserTimeZone } from './timeZone.js'
import { usePersonalOption } from './usePersonalOption.js'

let vite
let Profile
let Settings
let AskUrgencyPanel
let CodexUsageDetails
let CodexUsageSources

before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  Profile = (await vite.ssrLoadModule('/src/Profile.jsx')).default
  Settings = (await vite.ssrLoadModule('/src/Settings.jsx')).default
  AskUrgencyPanel = (await vite.ssrLoadModule('/src/AskUrgencySettings.jsx')).AskUrgencyPanel
  const usage = await vite.ssrLoadModule('/src/CodexUsage.jsx')
  CodexUsageDetails = usage.CodexUsageDetails
  CodexUsageSources = usage.CodexUsageSources
})
after(() => vite?.close())

const theme = { mode: 'day', preference: '' }
const agent = { data: { actor: { id: 'Avery', name: 'Avery', kind: 'agent' } } }
const portal = { data: { actor: { name: 'Portal reader', kind: 'portal' }, sign_in_available: true } }

test('private quota presentation separates paid and reset credits, including unavailable values', () => {
  const usage = {
    sample: true, captured_at: '2026-11-01T12:00:00Z',
    buckets: [{ label: 'Codex', primary: { remaining_percent: 73.5, duration_minutes: 300, resets_at: null },
      secondary: { remaining_percent: 0, duration_minutes: 10080, resets_at: 1793548800 } }],
    paid_balance: '25.50', paid_unlimited: false, reset_credits: 0,
  }
  const html = renderToStaticMarkup(React.createElement(CodexUsageDetails, { usage }))
  assert.match(html, /Sample data/)
  assert.match(html, /5-hour window.*73.5% remaining.*Reset time unavailable/)
  assert.match(html, /7-day window.*>0% remaining.*Resets/)
  assert.match(html, /<dt>Paid credits<\/dt><dd>25.50<\/dd>/)
  assert.match(html, /<dt>Rate-limit reset credits<\/dt><dd>0<\/dd>/)
  const unlimited = renderToStaticMarkup(React.createElement(CodexUsageDetails, {
    usage: { ...usage, paid_unlimited: true, reset_credits: null },
  }))
  assert.match(unlimited, /<dt>Paid credits<\/dt><dd>Unlimited<\/dd>/)
  assert.match(unlimited, /<dt>Rate-limit reset credits<\/dt><dd>Unavailable<\/dd>/)
})

test('private quota sources show independent capture and availability', () => {
  const html = renderToStaticMarkup(React.createElement(CodexUsageSources, { data: { sources: [
    { label: 'Source A', usage: { sample: true, captured_at: '2026-11-01T12:00:00Z', buckets: [], paid_balance: '25.50' } },
    { label: 'Source B', usage: null },
  ] } }))
  assert.match(html, /<h3>Source A<\/h3>.*Sample data.*Last read <time datetime="2026-11-01T12:00:00Z">/i)
  assert.match(html, /Paid credits.*25.50.*<h3>Source B<\/h3><p>Codex usage is unavailable.<\/p>$/)
})

test('pre-paint scheme and React agree on explicit, system and unavailable storage', () => {
  const script = readFileSync(new URL('../public/assets/theme.js', import.meta.url), 'utf8')
  for (const [stored, systemDark, expected] of [
    ['day', true, 'light'], ['night', false, 'dark'],
    [null, true, 'dark'], ['invalid', false, 'light'], [new Error('Storage disabled'), true, 'dark'],
  ]) {
    const root = { dataset: {} }
    const meta = {}
    runInNewContext(script, {
      localStorage: {
        getItem(key) {
          assert.equal(key, 'tasks-board.theme')
          if (stored instanceof Error) throw stored
          return stored
        },
      },
      document: { documentElement: root, querySelector: () => meta },
      matchMedia: query => {
        assert.equal(query, '(prefers-color-scheme: dark)')
        return { matches: systemDark }
      },
    })
    const preference = stored === 'day' || stored === 'night' ? stored : undefined
    assert.equal(root.dataset.theme, preference)
    assert.equal(root.dataset.colorScheme, expected)
    assert.equal(meta.content, expected)
    assert.equal(effectiveTheme(preference, systemDark), expected === 'dark' ? 'night' : 'day')
  }
})

test('Needs you defaults to previews and respects an explicit opt-out independently of Inbox', t => {
  t.after(() => { delete globalThis.window })
  function Preference() {
    const option = usePersonalOption('needs-you-ask-preview', 'viewer', true)
    return option.enabled ? 'on' : 'off'
  }
  const render = () => renderToStaticMarkup(React.createElement(Preference))
  assert.equal(render(), 'on')
  for (const saved of [null, 'false', 'true']) {
    globalThis.window = { localStorage: { getItem: () => saved } }
    assert.equal(render(), saved === 'false' ? 'off' : 'on')
  }
  delete globalThis.window
  const settings = renderToStaticMarkup(React.createElement(Settings, {
    session: agent, theme, fragment: '#settings?section=options', askPreview: { enabled: true },
  }))
  assert.match(settings, /Show Question and FYI previews in Needs you/)
  assert.doesNotMatch(settings, /Preview upcoming Asks and FYIs in Inbox/)
})

test('profile actions use a native disclosure button while editing lives in Settings', () => {
  const header = renderToStaticMarkup(React.createElement(Profile, { session: agent, fragment: '#reports', theme }))
  const panel = header.match(/aria-expanded="false" aria-controls="([^"]+)" aria-label="Avery’s profile"/)?.[1]
  assert.ok(panel)
  assert.match(header, /<button type="button" class="profile-toggle"/)
  assert.ok(header.includes(`<div id="${panel}" class="profile-actions" hidden="">`))
  assert.match(header, /role="group" aria-label="Color theme"/)
  assert.match(header, /aria-label="Auto" title="Auto" aria-pressed="true"/)
  assert.match(header, /aria-label="Day" title="Day" aria-pressed="false"/)
  assert.match(header, /aria-label="Night" title="Night" aria-pressed="false"/)
  assert.match(header, /href="#settings"[^>]*>.*?<span>Settings<\/span>/)
  assert.match(header, /<button type="button">Sign out<\/button>/)
  assert.doesNotMatch(header, /<form|Save profile/)

  const settings = renderToStaticMarkup(React.createElement(Settings, { session: agent, theme }))
  assert.match(settings, /<h1 id="settings">Settings/i)
  assert.match(settings, /Color theme/)
  assert.match(settings, /Display time zone/)
  assert.match(settings, /aria-pressed="true">Browser time zone<\/button>/)
  const zoneId = settings.match(/aria-describedby="([^"]+)"/)?.[1]
  assert.ok(zoneId)
  assert.ok(settings.includes(`class="settings-browser-zone" id="${zoneId}">${browserTimeZone}</p>`))
  assert.match(settings, /Role<input/)
  assert.match(settings, /Description<textarea/)
  assert.match(settings, /Avatar<input/)
  assert.match(settings, />Save profile<\/button>/)
})

test('Settings shows labeled native theme radios with the saved option checked', () => {
  for (const preference of ['', 'day', 'night']) {
    const settings = renderToStaticMarkup(React.createElement(Settings, { session: portal, theme: { ...theme, preference } }))
    const group = settings.match(/<fieldset[^>]*><legend>Color theme<\/legend>(.*?)<\/fieldset>/)?.[1]
    assert.ok(group)
    const radios = [...group.matchAll(/<label><input type="radio" name="color-theme"( checked="")? value="([^"]*)"\/>(Day|Night|Auto)<\/label>/g)]
    assert.deepEqual(radios.map(([, , value, label]) => [value, label]), [['day', 'Day'], ['night', 'Night'], ['', 'Auto']])
    assert.deepEqual(radios.filter(([, checked]) => checked).map(([, , value]) => value), [preference])
    assert.doesNotMatch(group, /<select|role=|tabindex=/i)
  }
})

test('Appearance offers named project colors only with a project and ignores unknown presets', () => {
  const props = { session: agent, theme, projects: [{ prefix: 'T', title: 'Taskboard' }, { prefix: 'D', title: 'Design' }] }
  assert.doesNotMatch(renderToStaticMarkup(React.createElement(Settings, props)), /class="project-color-choice"/)
  for (const value of [...projectColors.map(([id]) => id), '#abcdef', null]) {
    const color = projectColor(value)
    const settings = renderToStaticMarkup(React.createElement(Settings, {
      ...props, accent: { project: 'D', color },
    }))
    assert.doesNotMatch(settings, /Blockers view|Impact map/)
    assert.match(settings, /project-color-controls.*Project for color · Design.*Project color ·/)
    const expected = value === '#abcdef' || value === null ? '' : value
    const swatches = [...settings.matchAll(/class="project-color-choice" data-accent="([^"]*)">([^<]+)</g)]
    assert.deepEqual(swatches.slice(1).map(([, id, label]) => [id, label]), projectColors)
    assert.equal(swatches[0][1], expected)
    assert.ok(settings.includes('aria-label="Project color · ' + swatches[0][2] + '"'))
  }
})

test('only signed-in agents and humans have a Sign out action', () => {
  const human = { data: { actor: { id: 'River', name: 'River', kind: 'human' } } }
  const local = { data: { actor: { name: 'Local reader', kind: 'local' } } }
  for (const session of [agent, human]) {
    const header = renderToStaticMarkup(React.createElement(Profile, { session, fragment: '#reports', theme }))
    assert.match(header, />Sign out<\/button>/)
    assert.doesNotMatch(header, />Sign in with Raft<\/a>/)
  }
  for (const session of [portal, local, { error: { status: 401 } }]) {
    const header = renderToStaticMarkup(React.createElement(Profile, { session, fragment: '#reports', theme }))
    assert.doesNotMatch(header, />Sign out<\/button>/)
  }
})

test('portal and signed-out viewers can change appearance and still sign in', () => {
  const night = { ...theme, mode: 'night', preference: 'night' }
  for (const session of [portal, { error: { status: 401 } }]) {
    const header = renderToStaticMarkup(React.createElement(Profile, { session, fragment: '#task-1', theme: night }))
    assert.match(header, /aria-label="Not signed in"/)
    assert.match(header, />Not signed in<\/span>/)
    assert.match(header, /aria-label="Night" title="Night" aria-pressed="true"/)
    assert.match(header, /href="#settings"[^>]*>.*?<span>Settings<\/span>/)
    assert.match(header, /href="\.\/auth\/login\?return_to=%2Ftickets%2F1">Sign in with Raft<\/a>/)
    const settings = renderToStaticMarkup(React.createElement(Settings, { session, theme: night, timeZonePreference: 'UTC' }))
    assert.match(settings, /Color theme/)
    assert.match(settings, /aria-pressed="true">UTC<\/button>/)
    assert.doesNotMatch(settings, /settings-browser-zone|aria-describedby/)
    assert.match(settings, /href="\.\/auth\/login\?return_to=%2Fsettings"/)
    assert.doesNotMatch(settings, /<form|Save profile/)
  }
})

test('Ask urgency is scoped to signed users and a visible project', () => {
  const render = (session, project, scope = '') => renderToStaticMarkup(React.createElement(Settings, {
    session, theme, project, projects: [{ prefix: 'T', title: 'Taskboard' }], fragment: '#settings?section=ask-urgency' + scope,
  }))
  assert.match(render(agent, 'T'), /Project for Ask urgency.*Loading Ask urgency/)
  for (const html of [render(agent, 'D'), render(agent, 'T', '&scope=all')]) {
    assert.match(html, /Project for Ask urgency.*Choose a project/)
    assert.doesNotMatch(html, /Loading Ask urgency/)
  }
  assert.doesNotMatch(render(portal, 'T'), /Ask urgency/)
  assert.doesNotMatch(render({}, 'T'), /Ask urgency/)
})

test('Ask urgency keeps all labels, locks required levels and respects project edit access', () => {
  const levels = ['low', 'modest', 'normal', 'elevated', 'high', 'critical'].map(priority => ({
    priority, enabled: priority !== 'modest', label: priority === 'high' ? 'Today' : priority,
  }))
  const render = (can_edit, project = 'T', urgency_levels = levels) =>
    renderToStaticMarkup(React.createElement(AskUrgencyPanel, {
      project: 'T', projects: [{ prefix: 'T', title: 'Taskboard' }], resource: { data: { project, can_edit, urgency_levels } },
    }))
  const editable = render(true)
  assert.match(editable, /5 levels, from least to most urgent/)
  assert.equal(editable.match(/type="checkbox"/g).length, 6)
  assert.equal(editable.match(/type="checkbox" disabled=""/g).length, 3)
  assert.match(editable, /Modest display label.*value="modest"/)
  assert.match(editable, /High display label.*value="Today"/)
  assert.match(editable, /Save urgency levels/)
  assert.match(render(false), /<li>Today<[/]li>/)
  assert.doesNotMatch(render(false), /modest|<form|Save urgency levels/)
  assert.doesNotMatch(render(true, 'D'), /Today|<form/)
  assert.doesNotMatch(render(true, 'T', levels.slice(1)), /<form/)
})

test('Ask overflow remembers each viewer, project and list separately and tolerates blocked storage', async t => {
  const { useAskOverflow } = await vite.ssrLoadModule('/src/AskCapacity.jsx')
  const saved = new Map()
  globalThis.window = { localStorage: {
    getItem: key => saved.get(key) ?? null,
    setItem: (key, value) => saved.set(key, value),
  } }
  t.after(() => { delete globalThis.window })
  let option
  function Preference({ viewer, project, view }) {
    option = useAskOverflow(viewer, project, view)
    return option.enabled ? 'open' : 'closed'
  }
  const render = (viewer = 'Sam', project = 'T', view = 'reports') =>
    renderToStaticMarkup(React.createElement(Preference, { viewer, project, view }))
  assert.equal(render(), 'closed')
  option.choose(true)
  assert.equal(render(), 'open')
  assert.equal(render('Lee'), 'closed')
  assert.equal(render('Sam', 'LAB'), 'closed')
  assert.equal(render('Sam', 'T', ['inbox', 'open', '', 'all']), 'closed')
  assert.equal(render(), 'open')
  option.choose(false)
  assert.equal(render(), 'closed')
  globalThis.window = { get localStorage() { throw new Error('Blocked') } }
  assert.equal(render(), 'closed')
  assert.doesNotThrow(() => option.choose(true))
})
