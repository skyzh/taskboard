import engine from '@mermaid-js/tiny/dist/mermaid.tiny.js?raw'
import bootstrap from './mermaidFrame.js?raw'

let frame
let nextId = 0
let pending = Promise.resolve()

function rendererFrame() {
  const node = document.createElement('iframe')
  // Load the two bundled scripts with the board's lazy module. The opaque
  // frame needs neither network access nor a session on the asset host.
  const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(16))))
  node.setAttribute('sandbox', 'allow-scripts')
  node.setAttribute('aria-hidden', 'true')
  node.tabIndex = -1
  node.className = 'mermaid-renderer-frame'
  node.srcdoc = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; script-src 'nonce-${nonce}'">` +
    [engine, bootstrap].map(source =>
      `<script nonce="${nonce}">${source.replace(/<\/script/gi, '<\\/script')}</script>`).join('')
  return node
}

function run(text, signal) {
  signal?.throwIfAborted()
  const id = ++nextId
  return new Promise((resolve, reject) => {
    const node = frame ?? rendererFrame()
    function finish(value) {
      node.removeEventListener('load', send)
      window.clearTimeout(timeout)
      window.removeEventListener('message', receive)
      signal?.removeEventListener('abort', reset)
      if (typeof value?.svg === 'string') resolve(value)
      else reject(new Error('The diagram could not be rendered.'))
    }
    function reset() {
      node.remove()
      frame = null
      finish()
    }
    function receive(event) {
      if (event.source === node.contentWindow && event.data?.id === id) finish(event.data)
    }
    function send() {
      node.contentWindow.postMessage({ id, text }, '*')
    }
    const timeout = window.setTimeout(reset, 8000)
    signal?.addEventListener('abort', reset, { once: true })
    window.addEventListener('message', receive)
    if (frame) send()
    else {
      frame = node
      frame.addEventListener('load', send, { once: true })
      document.body.append(frame)
    }
  })
}

export async function renderMermaid(text, signal) {
  // Mermaid renders serially. Only the active diagram owns a deadline.
  const result = pending.then(() => run(text, signal))
  pending = result.then(() => {}, () => {})
  const { svg, alt, width } = await result
  return {
    src: `data:image/svg+xml,${encodeURIComponent(svg)}`,
    alt: alt || 'Mermaid diagram',
    width: Number.isFinite(width) && width > 0 ? Math.ceil(width) : undefined,
  }
}
