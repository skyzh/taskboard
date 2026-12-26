import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import process from 'node:process'
import { fileURLToPath } from 'node:url'
import { parseArgs } from 'node:util'
import { build } from 'esbuild'
import MarkdownIt from 'markdown-it'
import { chromium } from 'playwright'

// Keep the board's sandbox and rendering options. Change only the engine
// when the author supplies a local browser bundle for another reader.
async function bundle(engine) {
  const entry = new URL('./src/mermaidRenderer.js', import.meta.url)
  const require = createRequire(entry)
  const result = await build({
    entryPoints: [fileURLToPath(entry)],
    bundle: true, write: false, format: 'iife', globalName: 'renderer',
    plugins: [{
      name: 'raw-renderer-scripts',
      setup(build) {
        build.onResolve({ filter: /\?raw$/ }, ({ path }) => ({
          path: engine && path.startsWith('@mermaid-js/') ? engine : require.resolve(path.slice(0, -4)),
          namespace: 'raw',
        }))
        build.onLoad({ filter: /.*/, namespace: 'raw' }, async ({ path }) => ({
          contents: await readFile(path, 'utf8'), loader: 'text',
        }))
      },
    }],
    logLevel: 'silent',
  })
  return result.outputFiles[0].text
}

async function main() {
  const { positionals, values } = parseArgs({
    allowPositionals: true, options: { reader: { type: 'string', multiple: true } },
  })
  const readers = new Map([['Taskboard', null]])
  for (const spec of values.reader ?? []) {
    const match = /^([^=]+)=(.+)$/.exec(spec)
    if (!match || readers.has(match[1])) throw new Error('Each --reader needs a unique name=local-bundle.js')
    readers.set(match[1], match[2])
  }
  if (positionals.length !== 1) throw new Error('Usage: node web/preflight-mermaid.mjs FILE.md [--reader name=local-bundle.js]')
  const [file] = positionals
  const markdown = new MarkdownIt({ html: false, linkify: true })
  const diagrams = markdown.parse(await readFile(file, 'utf8'), {})
    .filter(token => token.type === 'fence' && token.info.trim() === 'mermaid')
  if (!diagrams.length) throw new Error(`${file}: no Mermaid fences found`)

  const browser = await chromium.launch()
  try {
    for (const [name, engine] of readers) {
      const page = await browser.newPage({ offline: true, serviceWorkers: 'block' })
      try {
        await page.route('**/*', route => route.request().url() === 'https://board.test/'
          ? route.fulfill({ contentType: 'text/html', body: '<body></body>' }) : route.abort())
        await page.goto('https://board.test/')
        await page.addScriptTag({ content: await bundle(engine) })
        for (const [index, token] of diagrams.entries()) {
          const ok = await page.evaluate(async text => {
            try {
              const image = new Image()
              image.src = (await window.renderer.renderMermaid(text)).src
              await image.decode()
              return true
            } catch {
              return false
            }
          }, token.content)
          console.log(`${file}:${token.map[0] + 1} diagram ${index + 1} [${name}] ${ok ? 'passed' : 'failed'}`)
          if (!ok) process.exitCode ??= 1
        }
      } catch (error) {
        console.error(`[${name}] reader setup failed: ${error.message}`)
        process.exitCode = 2
      } finally {
        await page.close()
      }
    }
  } finally {
    await browser.close()
  }
}

main().catch(error => {
  console.error(error.message)
  process.exitCode = 2
})
