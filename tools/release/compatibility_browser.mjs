import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { pathToFileURL } from 'node:url'

const [module, origin, expectedHtml, expectedTitle, manifest, executablePath] = process.argv.slice(2)
const manifestRows = (await readFile(manifest, 'utf8')).trim().split('\n')
const expectedAssets = new Map(manifestRows.map(row => [row.slice(66), row.slice(0, 64)]))
assert.equal(expectedHtml, expectedAssets.get('web/dist/index.html'))
const { chromium } = await import(pathToFileURL(module).href)
const browser = await chromium.launch({ headless: true, executablePath })
try {
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    extraHTTPHeaders: { 'X-Portal-Upstream-Token': 'synthetic-portal-fixture' },
  })
  if (process.env.TASKBOARD_COMPAT_BROWSER_COOKIE) {
    const [name, value] = process.env.TASKBOARD_COMPAT_BROWSER_COOKIE.split(/=(.*)/s, 2)
    await context.addCookies([{ name, value, domain: new URL(origin).hostname, path: '/tasks/', secure: true }])
    const session = await context.request.get(origin + '/tasks/api/v1/session')
    assert.equal((await session.json()).actor.name, 'Avery')
  }
  const page = await context.newPage()
  const errors = []
  const fetchedAssets = []
  function captureAsset(response) {
    const url = new URL(response.url())
    if (url.origin !== origin || !url.pathname.startsWith('/tasks/assets/')) return
    const member = 'web/dist/' + url.pathname.slice('/tasks/'.length)
    const read = response.body().then(bytes => {
      const digest = createHash('sha256').update(bytes).digest('hex')
      assert.equal(digest, expectedAssets.get(member), member)
      return [member, digest]
    })
    // Attach a handler immediately. The drain still observes the original rejection.
    void read.catch(() => {})
    fetchedAssets.push(read)
  }
  page.on('response', captureAsset)
  page.on('pageerror', error => errors.push(error.message))
  try {
    const task = page.waitForResponse(
      response => new URL(response.url()).pathname === '/tasks/api/v1/tasks/2' && response.ok(),
      { timeout: 10000 },
    )
    // Navigation or HTML verification can fail before this response is awaited.
    void task.catch(() => {})
    const initial = await page.goto(origin + '/tasks/#task-2', { timeout: 10000 })
    const digest = createHash('sha256').update(await initial.body()).digest('hex')
    assert.equal(digest, expectedHtml)
    assert.equal((await (await task).json()).task.title, expectedTitle)
    await page.getByRole('heading', { name: expectedTitle, exact: true }).waitFor({ timeout: 10000 })
    const assets = {}
    for (let offset = 0; offset < fetchedAssets.length;) {
      const batch = fetchedAssets.slice(offset)
      for (const [member, hash] of await Promise.all(batch)) assets[member] = hash
      offset += batch.length
    }
    assert.deepEqual(errors, [])
    assert.ok(Object.keys(assets).some(path => path.endsWith('.js')))
    console.log(JSON.stringify({ old_html: digest, assets, chromium: browser.version(), task: 'T-2', rendered: true }))
  } finally {
    page.off('response', captureAsset)
  }
} finally {
  await browser.close()
}
