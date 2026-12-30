// Opt in on a fresh Questions page. Only names and durations enter User Timing.
const openLink = '.unified-inbox-section[data-state="open"] li:not([hidden]) a[href*="inbox-at="]'
const prefix = 'Questions: '

export function appTimes(resources, start, end) {
  const result = { inbox: [], request: [], ticket: [] }
  for (const entry of resources) {
    if (entry.startTime < start || !entry.responseEnd || entry.responseEnd > end || entry.initiatorType !== 'fetch') continue
    const path = new URL(entry.name).pathname
    const kind = path.endsWith('/api/v1/notifications/inbox') ? 'inbox'
      : path.endsWith('/api/v1/notifications/requests') ? 'request'
      : /\/api\/v1\/tasks\/[^/]+$/.test(path) ? 'ticket' : null
    const app = entry.serverTiming?.find(metric => metric.name === 'app')
    if (kind && app) result[kind].push(app.duration)
  }
  return result
}

function ready() {
  const params = new URLSearchParams(location.search)
  const request = params.get('attention-request')
  const decision = params.get('decision-request')
  if (!request && !decision) return false
  const ticket = document.getElementById('task-' + location.pathname.split('/').pop())
  const form = document.getElementById(request ? 'attention-reply-' + request : 'decision-form-' + decision)
  if (!form || !ticket?.contains(form) || !ticket.querySelector('.ticket-status-meta')) return false
  const footer = form.nextElementSibling
  return form.querySelectorAll('.decision-choices input:enabled').length > 1
    && footer?.querySelector('.inbox-preview [aria-current="step"]:enabled')
    && footer.querySelector('.acknowledgment-next:enabled:not([aria-disabled="true"]), .inbox-preview .decision-return')
}

export function installQuestionTiming() {
  if (location.hash !== '#question-timing' || !location.pathname.endsWith('/inbox')
    || new URLSearchParams(location.search).get('type') !== 'question') return
  let frame
  let first = true
  function cancel() {
    cancelAnimationFrame(frame)
  }
  function measure(name, start, usable) {
    cancel()
    function check() {
      const end = performance.now()
      if (document.hidden || end - start > 30000) return
      if (!usable()) {
        frame = requestAnimationFrame(check)
        return
      }
      const detail = appTimes(performance.getEntriesByType('resource'), start, end)
      performance.measure(prefix + name, { start, end, detail })
      if (name === 'first open') first = false
    }
    frame = requestAnimationFrame(check)
  }
  measure('initial page', 0, () => document.querySelector(openLink))
  document.addEventListener('click', event => {
    if (!event.target.closest || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    const link = event.target.closest(openLink)
    const next = event.target.closest('.acknowledgment-next, .inbox-up-next')
    if (next?.getAttribute('aria-disabled') === 'true') return
    cancel()
    if (link) measure(first ? 'first open' : 'open', performance.now(), ready)
    else if (next && next.closest('.task-detail')) {
      const previous = next.closest('.acknowledgment-footer')
      if (!previous) return
      measure('next', performance.now(), () => !previous.isConnected && ready())
    }
  }, true)
  window.addEventListener('popstate', cancel)
  document.addEventListener('visibilitychange', cancel)
}
