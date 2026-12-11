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

export async function checkGoalAlignment(page, base) {
  const url = new URL(base)
  const mount = url.pathname.replace(/\/$/, '')
  const listPath = `${mount}/api/v1/goals`
  const goalPath = `${listPath}/G-alignment`
  const imagePath = `${mount}/goal-alignment.png`
  const listRoute = candidate => candidate.pathname === listPath
  const goalRoute = candidate => candidate.pathname === goalPath
  const imageRoute = candidate => candidate.pathname === imagePath
  const owner = { name: 'Avery', avatar_url: imagePath }
  const goal = {
    goal_id: 'G-alignment', project: 'T', state: 'completed', title: 'Verify Goal alignment',
    owner: 'Avery', owner_profile: owner, last_activity_at: at,
  }
  await page.route(listRoute, route => route.fulfill({ json: { project: 'T', items: [goal] } }))
  await page.route(goalRoute, route => route.fulfill({ json: {
    ...goal,
    outcome: { at, actor: 'Avery', actor_profile: owner, note: 'Goal checked.' },
    linked_work: [{ ticket: 'T-1', title: 'Example work', owner: 'Sam', state: 'done', brief: 'Confirm the linked work.' }],
  } }))
  await page.route(imageRoute, route => route.fulfill({ contentType: 'image/png', body: avatar }))
  try {
    await page.goto(`${url.origin}${mount}/#reports?view=goals&project=T&status=all`)
    const outcomeRow = page.getByRole('list', { name: 'Goal outcomes' }).getByRole('listitem')
    await checkByline(outcomeRow.locator('.goal-list-meta').first(), 'strong')
    await page.getByRole('link', { name: goal.title }).press('Enter')
    await checkByline(page.locator('.goal-section[aria-label="Goal outcome"] > .event-meta'), 'strong')
    await checkByline(page.locator('.goal-final-outcome .event-meta'), 'time')
    const relationships = page.getByRole('region', { name: 'Relationships' })
    await relationships.getByText('Details for T-1', { exact: true }).click()
    await checkByline(relationships.locator('.goal-linked-details .event-meta'), '.status')
  } finally {
    await page.unroute(listRoute)
    await page.unroute(goalRoute)
    await page.unroute(imageRoute)
  }
}
