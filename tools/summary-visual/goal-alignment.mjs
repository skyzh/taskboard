import assert from 'node:assert/strict'

const at = '2026-11-30T18:00:00Z'
const avatar = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jH7sAAAAASUVORK5CYII=', 'base64')

async function checkByline(row, neighbor) {
  await row.waitFor()
  const measurements = await row.evaluate((element, selector) => {
    const person = element.querySelector('.inline-profile')
    const portrait = person.querySelector('.assignee-avatar')
    const wrapper = portrait?.closest('.inline-media')
    function baseline(text) {
      const marker = document.createElement('span')
      marker.style.cssText = 'display:inline-block;width:0;height:0;margin:0;padding:0;border:0;vertical-align:baseline'
      text.append(marker)
      const y = marker.getBoundingClientRect().top
      marker.remove()
      return y
    }
    const text = document.createRange()
    text.setStartAfter(wrapper)
    text.setEnd(person, person.childNodes.length)
    const { top: textTop, height: textHeight } = text.getBoundingClientRect()
    const { top: photoTop, height: photoHeight } = portrait.getBoundingClientRect()
    return {
      inlineAlignment: wrapper && getComputedStyle(wrapper).verticalAlign,
      baselineDelta: Math.abs(baseline(person) - baseline(element.querySelector(selector))),
      portraitDelta: Math.abs(photoTop + photoHeight / 2 - textTop - textHeight / 2),
    }
  }, neighbor)
  assert.equal(measurements.inlineAlignment, 'middle')
  assert.ok(measurements.baselineDelta < 0.5, `Goal text baselines differ: ${JSON.stringify(measurements)}`)
  assert.ok(measurements.portraitDelta <= 2.5, `Goal avatar is off center: ${JSON.stringify(measurements)}`)
}

export async function checkGoalAlignment(page, base, checkColumns) {
  const url = new URL(base)
  const mount = url.pathname.replace(/\/$/, '')
  const listPath = `${mount}/api/v1/goals`
  const goalPath = `${listPath}/G-alignment`
  const imagePath = `${mount}/goal-alignment.png`
  const activityRoute = candidate => candidate.pathname === `${mount}/api/v1/reports/goal-activity`
  const listRoute = candidate => candidate.pathname === listPath
  const goalRoute = candidate => candidate.pathname === goalPath
  const imageRoute = candidate => candidate.pathname === imagePath
  const sessionRoute = candidate => candidate.pathname === `${mount}/api/v1/session`
  const owner = { name: 'Avery', avatar_url: imagePath }
  const goal = {
    goal_id: 'G-alignment', project: 'T', state: 'stopped', title: 'Verify Goal alignment',
    owner: 'Avery', owner_profile: owner, last_activity_at: at,
    advance_mode: null, idle_advance: { enabled: true }, assessment: {
      source: 'on_demand', at, event_id: 29, reason: 'Assessment rationale.',
    },
  }
  const assessmentOnly = { ...goal, goal_id: 'G-assessment', title: 'Verify Goal assessment' }
  const reviewNote = 'Shared Review note. '.repeat(20).trim()
  const listFragment = '#reports?view=goals&project=T&status=all'
  const publicUrl = `${url.origin}${mount}/${listFragment}`
  let signedIn = false
  await page.route(sessionRoute, route => route.fulfill({ json: {
    actor: signedIn ? { id: 'Avery', kind: 'human', name: 'Avery' } : { id: null, kind: 'portal', name: 'Portal reader' },
    sign_in_available: true,
  } }))
  await page.route(activityRoute, route => route.fulfill({ json: { items: [], recent_activity: [
    { ...goal, kind: 'state', state: 'open', event_id: 27, at, actor: 'Avery' },
  ] } }))
  await page.route(listRoute, route => route.fulfill({ json: { project: 'T', items: [
    { ...goal, latest_review: { at, event_id: 28, note: reviewNote } }, assessmentOnly,
  ] } }))
  await page.route(goalRoute, route => route.fulfill({ json: {
    ...goal,
    outcome: { at, actor: 'Avery', actor_profile: owner, note: 'Goal checked.' },
    relationships: [],
    linked_work: [{ ticket: 'T-1', title: 'Example work', owner: 'Sam', state: 'done', brief: 'Confirm the linked work.' }],
  } }))
  await page.route(imageRoute, route => route.fulfill({ contentType: 'image/png', body: avatar }))
  try {
    await page.goto(publicUrl)
    if (checkColumns) await checkColumns()
    const rows = page.getByRole('list', { name: 'Goal outcomes' }).getByRole('listitem')
    const outcomeRow = rows.filter({ has: page.getByRole('link', { name: goal.title, exact: true }) })
    const assessmentRow = rows.filter({ has: page.getByRole('link', { name: assessmentOnly.title, exact: true }) })
    async function presentation() {
      await outcomeRow.waitFor()
      return outcomeRow.evaluate(row => {
        const heading = row.querySelector('h2')
        const { x, width } = row.getBoundingClientRect()
        return { style: row.className, headingStyle: heading.className, x, width }
      })
    }
    const publicPresentation = await presentation()
    await outcomeRow.getByText(reviewNote, { exact: true }).waitFor()
    assert.ok(await outcomeRow.locator('.goal-row-evidence').evaluate(el => el.scrollHeight <= el.clientHeight + 1))
    await assessmentRow.getByText('Assessment rationale.', { exact: true }).waitFor()
    await outcomeRow.getByRole('link', { name: /Assessed/ }).waitFor()
    assert.equal(await outcomeRow.getByText('Keep exploring').count(), 0)
    signedIn = true
    await page.goto(`${url.origin}${mount}/?fixture=signed${listFragment}`)
    await outcomeRow.getByText(reviewNote, { exact: true }).waitFor()
    await assessmentRow.getByText('Assessment rationale.', { exact: true }).waitFor()
    assert.deepEqual(await presentation(), publicPresentation)
    await outcomeRow.getByRole('link', { name: /Assessed/ }).waitFor()
    assert.equal(await outcomeRow.getByText('Keep exploring').count(), 0)

    signedIn = false
    await page.goto(publicUrl)
    await checkByline(outcomeRow.locator('.goal-list-meta').first(), 'strong')
    await rows.getByRole('link', { name: goal.title }).press('Enter')
    await checkByline(page.locator('.goal-section[aria-label="Goal outcome"] > .event-meta'), 'strong')
    await checkByline(page.locator('.goal-final-outcome .event-meta'), 'time')
    const relationships = page.getByRole('region', { name: 'Relationships' })
    await relationships.getByRole('link', { name: /T-1 Example work/ }).waitFor()
    await relationships.getByRole('link', { name: 'Open graph' }).waitFor()
    assert.equal(await relationships.locator('details').count(), 0)
    assert.equal(await relationships.getByText('Confirm the linked work.').count(), 0)
  } finally {
    await page.unroute(sessionRoute)
    await page.unroute(activityRoute)
    await page.unroute(listRoute)
    await page.unroute(goalRoute)
    await page.unroute(imageRoute)
  }
}
