import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite, Stats, TokenSnapshot
before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  Stats = (await vite.ssrLoadModule('/src/Stats.jsx')).default
  TokenSnapshot = (await vite.ssrLoadModule('/src/DailyTokens.jsx')).TokenSnapshot
})
after(() => vite?.close())

const snapshot = {
  scope: 'board', coverage: { tokens: 'local_codex' },
  window: { start: '2026-11-01T07:00:00Z', end: '2026-11-02T08:00:00Z', time_zone: 'America/Los_Angeles' },
  items: [
    { owner: 'avery', name: 'Avery', tokens: { input_tokens: 800, cached_input_tokens: 600,
      output_tokens: 200, reasoning_output_tokens: 50, total_tokens: 1000 } },
    { owner: 'blake', name: 'Blake', tokens: null },
    { owner: 'casey', name: 'Casey', tokens: { input_tokens: 0, output_tokens: 0, total_tokens: 0 } },
  ],
}
const render = changes => renderToStaticMarkup(React.createElement(TokenSnapshot, { report: { ...snapshot, ...changes } }))

test('board-wide snapshot uses the Pacific day, honors subsets and keeps zero distinct from unknown', () => {
  const html = render({})
  assert.match(html, /November 1, 2026 · Pacific time/)
  assert.match(html, /Recorded tokens · 1,000 · Coverage 2 of 3/)
  assert.match(html, /Avery.*Input 800 · Output 200.*<td>1,000<\/td>/)
  assert.match(html, /Blake<\/th><td>Unknown<\/td>/)
  assert.match(html, /Casey.*<td>0<\/td>/)
  assert.match(render({ items: [snapshot.items[2]] }), /Recorded tokens · 0/)
})

test('disabled, empty, unmeasured and out-of-scope snapshots never imply measured zero', () => {
  for (const changes of [{ window: null }, { scope: 'project' }, { coverage: {} }, { items: [] },
    { items: [snapshot.items[1]] }]) {
    const html = render(changes)
    assert.match(html, /Unknown/)
    assert.doesNotMatch(html, /Avery|Recorded tokens · 0/)
  }
})

test('Stats requires an eligible viewer and a current server capability before offering a closed panel', () => {
  const from = '2026-11-20T00:00:00Z', to = '2026-11-20T01:00:00Z'
  const show = (usageViewer, canRead) => renderToStaticMarkup(React.createElement(Stats, {
    usageViewer, statsResource: { data: {
      from, to, bucket_seconds: 3600, buckets: [{ from, to, dris: 1, workers: 0 }],
      activity: { tasks: [], agents: [], events: 0, completions: 0 }, worker_hours: { elapsed_seconds: 0 },
      can_read_agent_usage: canRead,
    } },
  }))
  assert.doesNotMatch(show(null, true), /Daily token usage/)
  assert.doesNotMatch(show('member', undefined), /Daily token usage/)
  const signed = show('member', true)
  assert.match(signed, /Daily token usage · Board-wide/)
  assert.doesNotMatch(signed, /Loading daily token usage|Recorded tokens/)
})
