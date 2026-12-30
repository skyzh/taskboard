import { request } from './data.js'

// This entry module runs before React DOM and the route components evaluate.
// Only the mounted app receives the one-shot reader. Demos use normal reads.
const path = '/session?revision=true'

export function questionSession(url, base) {
  if (url.origin !== base.origin || !url.pathname.startsWith(base.pathname)) return
  const route = url.pathname.slice(base.pathname.length)
  const params = url.searchParams
  const inbox = ['inbox', 'notifications'].includes(route) && params.get('type') === 'question'
  const ticket = /^tickets\/(?:[A-Z][A-Z0-9]{0,7}-)?[1-9]\d{0,18}$/.test(route)
    && params.has('inbox-at') && ['attention-request', 'decision-request'].some(key =>
      /^[1-9]\d{0,18}$/.test(params.get(key) || ''))
  if (!inbox && !ticket) return

  const controller = new AbortController()
  let opening = request(path, { signal: controller.signal })
  // A failure can arrive before mount. The reader still receives the rejection.
  opening.catch(() => {})
  return (target, options) => {
    const pending = opening
    opening = null
    if (!pending || target !== path) {
      controller.abort()
      return request(target, options)
    }
    options.signal.addEventListener('abort', () => controller.abort(), { once: true })
    return pending
  }
}

export const readSession = typeof document === 'undefined' ? undefined
  : questionSession(new URL(location.href), new URL(document.baseURI))
