import React from 'react'

export const defaultSiteBranding = { name: 'Taskboard', credit: 'hidden' }

export function readSiteBranding(document) {
  const name = document.querySelector('meta[name="tasks-site-name"]')?.content.trim()
  const credit = document.querySelector('meta[name="tasks-site-credit"]')?.content
  return {
    name: name || defaultSiteBranding.name,
    credit: credit === 'footer' || credit === 'below-name' ? credit : defaultSiteBranding.credit,
  }
}

export function CompactSiteCredit({ credit }) {
  if (credit !== 'below-name') return null
  return <small className="site-credit-compact">
    <span aria-hidden="true">Taskboard</span>
    <span className="visually-hidden">Powered by Taskboard</span>
  </small>
}

export function SiteCreditFooter({ credit }) {
  if (credit !== 'footer') return null
  return <footer className="site-credit-footer">
    <a href="https://github.com/skyzh/taskboard">Powered by Taskboard</a>
  </footer>
}
