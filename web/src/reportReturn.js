export const reportTicketSelector = '.report-owner a[data-ticket-fragment], .queued-asks a[data-ticket-fragment]'

export function reportTicketRow(link) {
  return link.closest('[data-report-row]')?.dataset.reportRow
}

// Several rows may link to the same blocker. A removed row has no substitute.
export function findReportTicket(root, { href, row }) {
  if (!row) return null
  return [...root.querySelectorAll(reportTicketSelector)].find(link => link.href === href && reportTicketRow(link) === row)
}
