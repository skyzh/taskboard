export const reportTicketSelector = '.report-owner a[data-ticket-fragment], .report-owner a[data-report-activity], .queued-asks a[data-ticket-fragment]'

export function reportTicketRow(link) {
  return link.closest('[data-report-row]')?.dataset.reportRow
}

// Several rows may link to the same blocker. A removed row has no substitute.
export function findReportTicket(root, { href, row }) {
  if (!row) return null
  return [...root.querySelectorAll(reportTicketSelector)].find(link => link.href === href && reportTicketRow(link) === row)
}

export const activityTicketSelector = '.my-activity .event-ticket a[data-ticket-fragment]'

// Watched tickets recur in the feed. Match the event even if newer rows arrived.
export function findActivityTicket(section, { href, eventId }) {
  if (!eventId) return null
  return [...section.querySelectorAll(activityTicketSelector)].find(link =>
    link.href === href && link.closest('[data-event-id]')?.dataset.eventId === eventId && link.getClientRects().length)
}
