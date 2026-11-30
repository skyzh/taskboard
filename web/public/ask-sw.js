const scope = self.registration.scope
const inbox = '#notifications-needs-me'
const genericBody = 'You have a new request.'
const taskHref = /^#task-([A-Z][A-Z0-9]{0,7}-)?([1-9]\d*)\?(decision|attention)-request=([1-9]\d*)$/

function hasOccurrence({ kind, ask_id, ticket }) {
  return (kind === 'decision' || kind === 'attention')
    && Number.isSafeInteger(ask_id) && ask_id > 0
    && Number.isSafeInteger(ticket) && ticket > 0
}

function exactHref(href, { kind, ask_id, ticket }) {
  const match = typeof href === 'string' && href.match(taskHref)
  if (!match) return null
  const [, projectPrefix, ticketNumber, requestKind, requestId] = match
  // Other projects use their public ticket number, resolved by the signed lookup.
  return (projectPrefix || ticketNumber === String(ticket))
    && requestKind === kind && requestId === String(ask_id) ? href : null
}

self.addEventListener('push', event => {
  event.waitUntil((async () => {
    try {
      const payload = event.data?.json()
      if (typeof payload?.enrollment !== 'string' || !payload.enrollment) return
      const hasRequest = hasOccurrence(payload)
      const url = new URL('api/v1/notifications/browser-push', scope)
      if (hasRequest) {
        const { kind, ask_id, ticket } = payload
        url.search = new URLSearchParams({ kind, ask_id, ticket })
      }
      const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store' })
      if (!response.ok) return
      const { enrollment, include_details, notification } = await response.json()
      if (enrollment !== payload.enrollment) return
      const exact = hasRequest && exactHref(notification?.href, payload)
      const detailed = exact && include_details === true && typeof notification.title === 'string'
        && notification.title && typeof notification.body === 'string' && notification.body
      await self.registration.showNotification(detailed ? notification.title : 'Taskboard', {
        body: detailed ? notification.body : genericBody,
        data: { href: exact || inbox },
      })
    } catch {
      // An unverifiable enrollment must not display an alert.
    }
  })())
})

self.addEventListener('notificationclick', event => {
  event.notification.close()
  event.waitUntil((async () => {
    const href = event.notification.data?.href
    const destination = new URL(typeof href === 'string' && taskHref.test(href) ? href : inbox, scope).href
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    const existing = windows.find(client => client.url === destination)
    return existing ? existing.focus() : self.clients.openWindow(destination)
  })())
})
