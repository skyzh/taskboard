import React, { useEffect, useState } from 'react'
import { ReadPlaceholder } from './BoardOutage.jsx'
import { useTrackPageRefresh } from './readFeedback.js'

const renewEvery = 15000
const agentActivityHelp = 'Counts agents with recorded Taskboard activity in this scope in the past five minutes.'
let tabViewId
let visitNumber = 0

export default function ReportPresence({ scope }) {
  const [presence, setPresence] = useState()
  const [visiting, setVisiting] = useState(false)
  useTrackPageRefresh(visiting && presence === undefined)

  useEffect(() => {
    tabViewId ??= globalThis.crypto?.randomUUID?.()
    if (!tabViewId) {
      setPresence(null)
      return
    }
    const view = { view_id: tabViewId, ...(scope === 'all' ? { scope } : { project: scope }) }
    let visit = null

    function post(current, leave, signal) {
      const payload = { ...view, visit: current.number }
      return fetch('./api/v1/reports/presence', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(leave ? { ...payload, leave: true } : payload),
        keepalive: leave,
        signal,
      })
    }

    async function renew() {
      const current = visit
      if (!current || document.visibilityState !== 'visible' || !document.hasFocus()) return
      let next = null
      try {
        const signal = AbortSignal.any([current.controller.signal, AbortSignal.timeout(5000)])
        const response = await post(current, false, signal)
        if (response.ok) {
          const { count, active_agents: activeAgents } = await response.json()
          if (Number.isSafeInteger(count) && count >= 0) {
            next = { count, activeAgents: Number.isSafeInteger(activeAgents) && activeAgents >= 0 ? activeAgents : null }
          }
        }
      } catch {
        // Presence is optional on a usable Reports page.
      }
      if (visit === current) setPresence(next)
    }

    function leave() {
      if (!visit) return
      const current = visit
      current.controller.abort()
      visit = null
      setVisiting(false)
      void post(current, true).catch(() => {})
    }

    function syncVisibility() {
      if (document.visibilityState !== 'visible' || !document.hasFocus()) {
        leave()
      } else if (!visit) {
        visit = { number: ++visitNumber, controller: new AbortController() }
        setVisiting(true)
        void renew()
      }
    }

    syncVisibility()
    const interval = window.setInterval(renew, renewEvery)
    document.addEventListener('visibilitychange', syncVisibility)
    window.addEventListener('focus', syncVisibility)
    window.addEventListener('blur', syncVisibility)
    window.addEventListener('pagehide', leave)
    window.addEventListener('pageshow', syncVisibility)
    return () => {
      window.clearInterval(interval)
      document.removeEventListener('visibilitychange', syncVisibility)
      window.removeEventListener('focus', syncVisibility)
      window.removeEventListener('blur', syncVisibility)
      window.removeEventListener('pagehide', leave)
      window.removeEventListener('pageshow', syncVisibility)
      leave()
    }
  }, [scope])

  const { count, activeAgents } = presence || {}
  return (
    <span className="reports-viewer-count" aria-busy={presence === undefined}>
      <span className="reports-viewer-count-content">
        {presence === undefined ? <ReadPlaceholder label="viewer count" inline pending />
          : presence === null ? 'Viewer count unavailable' : `${count} ${count === 1 ? 'person' : 'people'} viewing`}
        {activeAgents != null && <>
          {' · '}
          <span title={agentActivityHelp}>
            {activeAgents} {activeAgents === 1 ? 'agent' : 'agents'} active
            <span className="visually-hidden reports-viewer-count-help">. {agentActivityHelp}</span>
          </span>
        </>}
      </span>
    </span>
  )
}
