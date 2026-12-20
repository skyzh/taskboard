// Run after the production build with node web/check-mermaid.mjs.
import assert from 'node:assert/strict'
import { readdir, readFile } from 'node:fs/promises'
import { chromium, webkit } from 'playwright'

const assets = new URL('./dist/assets/', import.meta.url)
const renderer = (await readdir(assets)).find(name => /^mermaidRenderer-.*\.js$/.test(name))
assert.ok(renderer)
const body = await readFile(new URL(renderer, assets))
for (const engine of [chromium, webkit]) {
  const browser = await engine.launch()
  try {
    const page = await browser.newPage()
    // Only the enclosing page can load the bundle. The sandbox has no asset access.
    await page.route('**/*', route => {
      const request = route.request()
      if (request.frame() !== page.mainFrame()) return route.abort()
      if (request.url().endsWith('/' + renderer)) return route.fulfill({ contentType: 'text/javascript', body })
      return route.fulfill({ contentType: 'text/html', body: '<body></body>' })
    })
    await page.goto('https://board.test/')
    const result = await page.evaluate(async name => {
      const { renderMermaid } = await import('/' + name)
      const draw = signal => renderMermaid('flowchart LR\nA-->B', signal)
      const deadlines = new Map()
      const schedule = window.setTimeout
      const cancel = window.clearTimeout
      let peak = 0
      window.setTimeout = (fn, ms, ...args) => {
        const id = schedule(fn, ms, ...args)
        if (ms === 8000) deadlines.set(id, fn)
        peak = Math.max(peak, deadlines.size)
        return id
      }
      window.clearTimeout = id => { deadlines.delete(id); cancel(id) }
      const batch = await Promise.all(Array.from({ length: 41 }, () => draw()))
      const stale = new AbortController()
      const active = draw()
      const queued = draw(stale.signal)
      stale.abort()
      const next = draw()
      await Promise.resolve()
      deadlines.values().next().value()
      const states = await Promise.allSettled([active, queued, next, renderMermaid('invalid')])
      return {
        peak, remaining: deadlines.size, states: states.map(item => item.status),
        valid: batch.every(image => image.src.startsWith('data:image/svg+xml,')),
        frames: [...document.querySelectorAll('iframe')].map(node => node.sandbox.value),
      }
    }, renderer)
    assert.deepEqual(result, {
      peak: 1, remaining: 0, states: ['rejected', 'rejected', 'fulfilled', 'rejected'],
      valid: true, frames: ['allow-scripts'],
    })
  } finally {
    await browser.close()
  }
}
