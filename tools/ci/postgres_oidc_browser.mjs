import { checkReportRoster } from './report_roster.mjs'
import { checkInlineGraph } from './inline_graph.mjs'
import { checkReportReturn } from './report_return.mjs'
import { checkTeamReturn } from './team_return.mjs'
import assert from 'node:assert/strict'
import { pathToFileURL } from 'node:url'
import { checkGoalAlignment } from '../summary-visual/goal-alignment.mjs'

async function checkHumanAttention(page, board) {
  const metrics = {
    decisions_made: { count: 0, status: 'recorded' },
    questions_asked: { count: 4, status: 'recorded' },
    fyis_posted: { count: null, status: 'unavailable' },
  }
  const stats = url => url.pathname === '/tasks/api/v1/stats'
  const day = url => stats(url) && url.searchParams.get('period') === 'day'
  let releaseDay, releaseRetry
  let failDay = true
  const dayResponse = new Promise(resolve => { releaseDay = resolve })
  const retryResponse = new Promise(resolve => { releaseRetry = resolve })
  const handleStats = async route => {
    const response = await route.fetch()
    assert.ok(response.ok())
    const data = await response.json()
    const url = new URL(route.request().url())
    if (url.searchParams.has('project')) data.human_attention = day(url) ? {
      ...metrics, questions_asked: { count: 6, status: 'recorded' },
    } : metrics
    else delete data.human_attention
    if (day(url)) {
      if (failDay) {
        failDay = false
        await dayResponse
        await route.fulfill({ status: 503, json: { message: 'Stats is temporarily unavailable.' } })
        return
      }
      await retryResponse
    }
    await route.fulfill({ response, json: data })
  }
  await page.route(stats, handleStats)
  try {
    for (const [query, expected] of [
      ['project=T&period=hour', ['0', '4', 'Unavailable']],
      ['scope=all&period=week', ['Unavailable', 'Unavailable', 'Unavailable']],
    ]) {
      await page.goto(`${board}/stats?${query}`)
      await page.getByRole('heading', { name: 'Recorded activity and worker time', exact: true }).waitFor()
      const firstPanel = page.locator('.stats-page > section').first()
      await firstPanel.getByRole('heading', { name: 'Human attention', exact: true }).waitFor()
      assert.deepEqual(await firstPanel.locator('dt').allTextContents(),
        ['Decisions made', 'Questions asked', 'FYIs posted'])
      assert.deepEqual(await firstPanel.locator('dd').allTextContents(), expected)
    }

    await page.goto(`${board}/stats?project=T&period=hour`)
    const panel = page.getByRole('region', { name: 'Human attention', exact: true })
    const hourLabel = panel.getByText('Interaction counts for the past hour.', { exact: true })
    await panel.getByText('Unavailable', { exact: true }).waitFor()
    const period = page.getByLabel('Time period')
    await period.focus()
    const before = await panel.boundingBox()
    const pending = page.waitForRequest(request => day(new URL(request.url())))
    const failed = page.waitForResponse(response => day(new URL(response.url())) && response.status() === 503)
    await period.selectOption('day')
    await pending
    assert.ok(await period.evaluate(node => node === document.activeElement))
    assert.deepEqual(await panel.boundingBox(), before)
    assert.ok(await hourLabel.isVisible())
    assert.deepEqual(await panel.locator('dd').allTextContents(), ['0', '4', 'Unavailable'])
    releaseDay()
    await failed

    const retry = page.getByRole('button', { name: 'Retry', exact: true })
    await retry.focus()
    const retryPosition = await retry.boundingBox()
    assert.ok(await hourLabel.isVisible())
    assert.deepEqual(await panel.boundingBox(), before)
    const retryRequest = page.waitForRequest(request => day(new URL(request.url())))
    const saved = page.waitForResponse(response => day(new URL(response.url())) && response.ok())
    await retry.press('Enter')
    await retryRequest
    assert.ok(await retry.evaluate(node => node === document.activeElement))
    assert.deepEqual(await retry.boundingBox(), retryPosition)
    assert.ok(await hourLabel.isVisible())
    releaseRetry()
    await saved
    await panel.getByText('Interaction counts for the past day.', { exact: true }).waitFor()
    assert.deepEqual(await panel.locator('dd').allTextContents(), ['0', '6', 'Unavailable'])
    assert.deepEqual(await panel.boundingBox(), before)
  } finally {
    releaseDay()
    releaseRetry()
    await page.unroute(stats, handleStats)
  }
}

async function checkResourcesReturn(page, board) {
  const queue = board + '/tasks?project=T'
  const resources = page.getByRole('link', { name: 'Resources', exact: true })
  const back = page.getByRole('link', { name: 'Back to Tasks', exact: true })
  await page.goto(queue)
  await resources.press('Enter')
  await page.waitForURL(board + '/resources?project=T')
  await back.press('Enter')
  await page.waitForURL(queue)
  const focusedResources = resources.and(page.locator(':focus'))
  await focusedResources.waitFor()

  await page.keyboard.press('Enter')
  await back.waitFor()
  await back.focus()
  await page.goBack()
  await page.waitForURL(queue)
  await focusedResources.waitFor()

  await page.keyboard.press('Enter')
  await back.waitFor()
  const tasks = page.getByRole('link', { name: 'Tasks', exact: true })
  await tasks.focus()
  await page.goBack()
  await page.waitForURL(queue)
  assert.ok(await tasks.evaluate(link => link === document.activeElement))
}

const [origin, module] = process.argv.slice(2)
const { chromium } = await import(pathToFileURL(module).href)
const browser = await chromium.launch({ headless: true, executablePath: process.env.TASKBOARD_CI_BROWSER })
try {
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    extraHTTPHeaders: { 'X-Portal-Upstream-Token': 'synthetic-portal-fixture' },
  })
  const board = origin + '/tasks'
  assert.equal((await context.request.get(board + '/api/v1/tasks')).status(), 401)
  const page = await context.newPage()
  await page.goto(board + '/auth/login?return_to=%2Ftasks%3Fproject%3DT')
  await page.waitForURL(board + '/tasks?project=T')
  await page.getByRole('heading', { name: 'Queue', exact: true }).waitFor()
  const session = await context.request.get(board + '/api/v1/session')
  const { actor, sign_in_provider } = await session.json()
  assert.equal(actor.kind, 'human')
  assert.equal(sign_in_provider, 'oidc')
  assert.equal((await context.request.get(board + '/api/v1/tasks')).status(), 200)
  assert.equal((await context.request.get(board + '/api/v1/raft/context')).status(), 404)
  assert.equal((await context.request.get(board + '/api/v1/personal-agents/access')).status(), 404)
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 850 })
    await checkResourcesReturn(page, board)
    await checkGoalAlignment(page, board)
    await checkHumanAttention(page, board)
    await checkReportRoster(page, board)
  }
  await checkInlineGraph(context, board)
  await page.clock.install()
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 850 })
    await checkTeamReturn(page, board)
    await checkReportReturn(page, board)
  }
  console.log('PostgreSQL OIDC browser passed mounted sign-in, project return, human-only session, Resources return focus, signed Human attention, inline graph loading and fallback, Team roster controls and Team ticket return.')
} finally {
  await browser.close()
}
