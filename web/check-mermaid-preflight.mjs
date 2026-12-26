import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const cli = fileURLToPath(new URL('./preflight-mermaid.mjs', import.meta.url))
const cwd = await mkdtemp(join(tmpdir(), 'mermaid-preflight-'))
function run(...args) {
  return spawnSync(process.execPath, [cli, 'note.md', ...args], { cwd, encoding: 'utf8' })
}

try {
  await writeFile(join(cwd, 'note.md'), [
    '```text', 'not a diagram', '```',
    '```mermaid', 'flowchart LR', 'A-->B', '```',
    '~~~mermaid', 'sequenceDiagram', 'Alice->>Bob: private example', '~~~',
  ].join('\n'))
  await writeFile(join(cwd, 'limited.js'), `
    window.mermaid = {
      initialize() {},
      async render(id, text) {
        if (text.startsWith('sequenceDiagram')) throw new Error(text)
        return { svg: '<svg viewBox="0 0 16 16"></svg>' }
      }
    }
  `)
  const local = run()
  assert.equal(local.status, 0, local.stderr)
  assert.equal(local.stdout, 'note.md:4 diagram 1 [Taskboard] passed\nnote.md:8 diagram 2 [Taskboard] passed\n')
  const limited = run('--reader', 'Limited=limited.js')
  assert.equal(limited.status, 1, limited.stderr)
  assert.equal(limited.stdout, local.stdout +
    'note.md:4 diagram 1 [Limited] passed\nnote.md:8 diagram 2 [Limited] failed\n')
  assert.equal(limited.stderr, '')
  const missing = run('--reader', 'Missing=missing.js', '--reader', 'Limited=limited.js')
  assert.equal(missing.status, 2)
  assert.match(missing.stderr, /\[Missing\] reader setup failed/)
  assert.equal(missing.stdout, limited.stdout)
  await writeFile(join(cwd, 'note.md'), '```mermaid\ninvalid\n```')
  const invalid = run()
  assert.equal(invalid.status, 1, invalid.stderr)
  assert.equal(invalid.stdout, 'note.md:1 diagram 1 [Taskboard] failed\n')
} finally {
  await rm(cwd, { recursive: true, force: true })
}
