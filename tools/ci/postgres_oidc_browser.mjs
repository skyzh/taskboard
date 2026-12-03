import assert from 'node:assert/strict'
import { pathToFileURL } from 'node:url'
import { checkGoalAlignment } from '../summary-visual/goal-alignment.mjs'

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
    await checkGoalAlignment(page, board)
  }
  console.log('PostgreSQL OIDC browser passed mounted sign-in, project return, and human-only session.')
} finally {
  await browser.close()
}
