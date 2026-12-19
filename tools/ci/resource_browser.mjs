// Run with node tools/ci/resource_browser.mjs after installing web dependencies and Chromium.
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

const require = createRequire(new URL('../../web/package.json', import.meta.url))
const { build } = require('esbuild')
const { chromium } = require('playwright')
const bundle = await build({
  bundle: true, write: false,
  stdin: { resolveDir: 'web', contents: `
    import { createElement } from 'react'
    import { createRoot } from 'react-dom/client'
    import { flushSync } from 'react-dom'
    import { useResource } from './src/data.js'

    const root = createRoot(document.body.appendChild(document.createElement('div')))
    window.calls = []
    window.fetch = (path, { signal }) => new Promise(resolve => {
      // Deliberately allow a late reply even after navigation.
      calls.push({ path, signal, reply: (label, status) => resolve(Response.json({ label }, { status })) })
    })
    window.events = []
    const trace = revision => event => events.push([revision, event])
    function Activity({ path, revision }) {
      const state = useResource(path, revision, { trace })
      window.retry = state.retry
      return [state.data?.label || '-', state.pending ? 'pending' : state.error?.status || 'ready'].join(' ')
    }
    window.show = (revision, path = '/reports/goal-activity?project=T') =>
      flushSync(() => root.render(createElement(Activity, { path, revision })))
    window.stopReading = () => root.unmount()
  ` },
})
const browser = await chromium.launch()
try {
  const page = await browser.newPage()
  await page.addScriptTag({ content: bundle.outputFiles[0].text })
  const status = text => page.waitForFunction(expected => document.body.textContent === expected, text, { timeout: 3000 })
  const signals = () => page.evaluate(() => calls.map(call => call.signal.aborted))

  await page.evaluate(() => { show(1); show(2); show(3); show(4) })
  assert.deepEqual(await signals(), [false])
  await status('- pending')
  await page.evaluate(() => calls[0].reply('first'))
  await status('first pending')
  assert.deepEqual(await signals(), [false, false])
  await page.evaluate(() => calls[1].reply('latest'))
  await status('latest ready')

  assert.deepEqual(await page.evaluate(() => events), [
    [1, 'receive'], [1, 'apply'], [4, 'receive'], [4, 'apply'],
  ])

  await page.evaluate(() => { show(5); show(6); calls[2].reply('unavailable', 503) })
  await page.waitForFunction(() => calls.length === 4)
  await status('latest pending')
  await page.evaluate(() => calls[3].reply('unavailable', 503))
  await status('latest 503')
  await page.evaluate(() => retry())
  await page.waitForFunction(() => calls.length === 5)
  await page.evaluate(() => calls[4].reply('recovered'))
  await status('recovered ready')

  await page.evaluate(() => { show(7); show(8); show(8, '/reports/goal-activity?project=B') })
  await status('- pending')
  assert.deepEqual((await signals()).slice(5), [true, false])
  await page.evaluate(() => { calls[6].reply('other'); calls[5].reply('stale') })
  await status('other ready')
  await page.evaluate(() => { show(9); show(10); stopReading(); calls[7].reply('late') })
  await page.waitForFunction(() => events.some(([revision, event]) => revision === 9 && event === 'stale'))
  assert.deepEqual(await page.evaluate(() => events.filter(([, event]) => event === 'error')), [
    [5, 'error'], [6, 'error'],
  ])
  assert.deepEqual((await signals()).slice(7), [true])
} finally {
  await browser.close()
}
