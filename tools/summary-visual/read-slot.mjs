import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'

export async function checkReadSlot(browser, base, evidence, layout) {
  const cases = layout === 'compact' ? [[320, 'fyi'], [320, 'watched'], [320, 'watched', true], [390, 'watched', true]]
    : [[1280, 'fyi'], [1280, 'watched']]
  const fixtures = JSON.parse(await readFile(new URL('synthetic-api.json', import.meta.url), 'utf8'))
  const sample = fixtures['/tasks/api/v1/reports?project=T&limit=20'].items
    .flatMap(report => report.tasks).find(task => task.key === 'T-1')
  const task = { ...sample, title: 'Prepare the export sample with a deliberately long title for narrow screens' }
  const name = task.dri_profile.name
  const at = new Date().toISOString()
  const activityAt = '2026-11-24T18:00:00Z'
  const recorded = { at, status: 'read' }
  const watched = { key: 'watched:2', kind: 'watched', id: 2, type: 'watched', at: activityAt,
    item: { id: 2, task_id: 1, task_key: 'T-1', task_title: task.title, at: activityAt, actor: name, actor_profile: task.dri_profile,
      action: 'log', label: 'Activity logged', note: 'The export passed.' } }
  const fyi = { id: 1, intent: 'fyi', raised_at: at, reason: 'The review passed.', sender: name,
    sender_profile: task.dri_profile, task_id: 1, task_key: 'T-1', task_title: task.title, revision: 0 }

  for (const [width, kind, deferred] of cases) {
    const page = await browser.newPage({ viewport: { width, height: 1050 }, reducedMotion: 'reduce' })
    let read = false
    try {
      await page.addInitScript(() => document.addEventListener('DOMContentLoaded', () => {
        document.documentElement.style.fontSize = '200%'
      }))
      await page.route(url => url.pathname.endsWith('/tasks/api/v1/session'), route => route.fulfill({
        json: { actor: { id: 'sam', kind: 'human', name: 'Sam' }, sign_in_available: true },
      }))
      await page.route(url => url.pathname.endsWith('/api/v1/tasks/T-1'), route => route.fulfill({
        json: { task, brief: '', checklist: [], sources: [], related_tasks: [], workers: [] },
      }))
      await page.route(url => url.pathname.endsWith('/api/v1/notifications/requests'), route => route.fulfill({
        json: { items: [{ ...fyi, handled_at: read ? at : null }], next_cursor: null },
      }))
      await page.route(url => url.pathname.endsWith('/api/v1/notifications/inbox'), route => route.fulfill({
        json: route.request().url().includes('event_id=2') ? {
          items: [{ ...watched, ...read ? { at, state: 'history', receipt: recorded }
            : { state: deferred ? 'deferred' : 'open', remind_on: deferred ? '2099-01-01' : null } }], next_cursor: null,
        } : { actionable_count: 1, items: [], next_cursor: null },
      }))
      const action = kind === 'fyi' ? '/notifications/requests/1/handled' : '/notifications/watched/2/acknowledge'
      await page.route(url => url.pathname.endsWith(action), route => {
        assert.equal(route.request().method(), 'POST')
        read = true
        return route.fulfill({ json: { id: 1, handled_at: at, acknowledged: true, acknowledged_at: at } })
      })
      const destination = kind === 'fyi' ? '#task-T-1?attention-request=1&decision-scope=T' : '#inbox?inbox-event=2&project=T'
      const region = page.getByRole('region', { name: kind === 'fyi' ? 'Acknowledgment' : 'Inbox message', exact: true })
      const actions = region.getByRole('group', { name: 'Inbox actions' })
      const original = actions.getByRole('button', { name: 'Mark read', exact: true })
      const receipt = actions.getByRole('button', { name: 'Read', exact: true })
      const geometry = async button => {
        const [control, section] = await Promise.all([button.boundingBox(), region.boundingBox()])
        assert.ok(control && section)
        return { x: control.x - section.x, y: control.y - section.y, width: control.width, height: control.height }
      }
      await page.goto(new URL(destination, base).href)
      await original.waitFor()
      const deferral = region.getByText(/^Deferred until/)
      if (deferred) await deferral.waitFor()
      const highlighted = button => button.evaluate(node => {
        const probe = document.createElement('span')
        probe.style.color = 'var(--green)'
        node.append(probe)
        const result = getComputedStyle(node).backgroundColor === getComputedStyle(probe).color
        probe.remove()
        return result
      })
      assert.equal(await highlighted(original), true, 'Mark read is primary on the last actionable item')
      const before = await geometry(original)
      const capture = phase => actions.screenshot({ path: join(evidence, `inbox-read-${kind}-${width}${deferred ? '-deferred' : ''}-${phase}.png`) })
      await capture('before')
      await original.press('Enter')
      for (const phase of ['after', 'reopened']) {
        if (phase === 'reopened') {
          const reopened = new URL(destination, base)
          reopened.searchParams.set('reopened', '1')
          await page.goto(reopened.href)
        }
        await receipt.waitFor()
        assert.equal(await receipt.getAttribute('aria-disabled'), 'true')
        if (deferred) assert.equal(await deferral.count(), 0)
        assert.equal(await highlighted(receipt), false, 'Read history stays neutral')
        const after = await geometry(receipt)
        for (const key of Object.keys(before)) {
          assert.ok(Math.abs(after[key] - before[key]) <= 1, `${kind} at ${width}px, ${phase} ${key}: ${before[key]} → ${after[key]}`)
        }
        await capture(phase)
      }
    } finally {
      await page.close()
    }
  }
}
