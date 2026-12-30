import assert from 'node:assert/strict'

export async function checkInlineGraph(context, board) {
  const guide = { id: 1, key: 'T-1', project: 'T', title: 'Deployment guide', summary: 'Check the build first.' }
  for (const missing of [true, false]) {
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    let release
    const pending = new Promise(resolve => { release = resolve })
    try {
      await page.route(url => url.pathname === '/tasks/api/v1/knowledge',
        route => route.fulfill({ json: { items: [guide] } }))
      await page.route('**/api/v1/tasks/T-1?knowledge_support=true',
        route => route.fulfill({ json: { task: guide, knowledge_support: { related: [], sources: [] } } }))
      await page.route('**/api/v1/knowledge/T-1/relationships', route => route.fulfill({ json: {
        center: { id: 'T-1', title: guide.title },
        nodes: [{ id: 'T-2', title: 'Build notes', type: 'knowledge', href: '#knowledge?entry=T-2' }],
        edges: [{ from: 'T-1', to: 'T-2', type: 'content' }],
      } }))
      if (missing) {
        await page.route('**/KnowledgeGraph-*.css', async route => {
          await pending
          await route.fulfill({ status: 404, contentType: 'text/css', body: '' })
        })
      }
      await page.goto(board + '/knowledge?scope=all', { waitUntil: 'domcontentloaded' })
      await page.locator('.knowledge-list').getByRole('link', { name: guide.title }).click()
      const detail = page.locator('.knowledge-detail')
      const back = detail.getByRole('link', { name: 'Back to Knowledge' })
      const graph = detail.getByRole('region', { name: 'Graph view' })
      if (missing) {
        await graph.getByText('Loading graph…').waitFor()
        await back.focus()
        release()
        await graph.getByText(/The graph could not load/).waitFor()
        assert.ok(await back.evaluate(link => link === document.activeElement))
      } else {
        await graph.getByRole('link', { name: /Build notes/ }).waitFor()
        await graph.locator('canvas').waitFor()
      }
      assert.ok(await detail.getByText(guide.summary).isVisible())
      await back.press('Enter')
      await page.locator('.knowledge-list').getByRole('link', { name: guide.title }).waitFor()
      await detail.waitFor({ state: 'hidden' })
      assert.deepEqual(errors, [])
    } finally {
      release()
      await page.close()
    }
  }
}
