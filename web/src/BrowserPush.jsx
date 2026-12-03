import React, { useEffect, useId, useState } from 'react'
import { request } from './data.js'

const path = '/notifications/browser-push'
const alertCategories = [
  ['question', 'Questions'],
  ['fyi', 'FYI'],
  ['watched', 'Watched tickets'],
]

function applicationKey(value) {
  return Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/')), character =>
    character.charCodeAt(0))
}

function BrowserPushSection({ children }) {
  const heading = useId()
  return (
    <section className="browser-push-settings" aria-labelledby={heading}>
      <h3 id={heading}>Browser notifications</h3>
      {children}
    </section>
  )
}

function Enrollment() {
  const [settings, setSettings] = useState(null)
  const [registration, setRegistration] = useState(null)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [includeDetails, setIncludeDetails] = useState(false)
  const [pendingCategories, setPendingCategories] = useState({})
  const detailsHelp = useId()
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      try {
        const data = await request(path, { signal: controller.signal, cache: 'no-store' })
        if (!data?.available) return
        await navigator.serviceWorker.register('./ask-sw.js')
        const worker = await navigator.serviceWorker.ready
        const subscription = await worker.pushManager.getSubscription()
        if (!controller.signal.aborted) {
          setRegistration(worker)
          setSettings(subscription ? data : { ...data, enrollment: null })
        }
      } catch (failure) {
        if (!controller.signal.aborted && failure.status !== 404) {
          setError('Browser notifications could not be set up in this browser.')
        }
      }
    }
    load()
    return () => controller.abort()
  }, [])

  async function enable() {
    setSaving(true)
    setError('')
    try {
      const subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: applicationKey(settings.public_key),
      })
      const body = subscription.toJSON()
      if (typeof settings.include_details === 'boolean') body.include_details = includeDetails
      if (settings.categories) body.categories = { ...settings.categories, ...pendingCategories }
      setSettings(await request(path, {
        method: 'PUT',
        body,
      }))
      setIncludeDetails(false)
      setPendingCategories({})
    } catch (failure) {
      setError(Notification.permission === 'denied'
        ? 'Notifications are blocked. Allow them in this browser’s settings and try again.'
        : failure.status === 401
          ? 'Sign in again to enable notifications on this browser.'
          : 'Could not enable browser notifications. Try again.')
    } finally {
      setSaving(false)
    }
  }

  async function disable() {
    setSaving(true)
    setError('')
    try {
      setSettings(await request(path, { method: 'DELETE' }))
      setIncludeDetails(false)
      setPendingCategories({})
      const subscription = await registration.pushManager.getSubscription()
      await subscription?.unsubscribe()
    } catch {
      setError('Could not finish turning off browser notifications. Check the current setting and try again.')
    } finally {
      setSaving(false)
    }
  }

  async function savePreference(body) {
    setSaving(true)
    setError('')
    try {
      setSettings(await request(path, { method: 'PATCH', body }))
    } catch (failure) {
      setError(failure.status === 401
        ? 'Sign in again to change browser notifications.'
        : 'Could not save browser notification preferences. Try again.')
    } finally {
      setSaving(false)
    }
  }

  function changeDetails(checked) {
    if (settings.enrollment) savePreference({ include_details: checked })
    else setIncludeDetails(checked)
  }

  function changeCategory(category, checked) {
    if (settings.enrollment) savePreference({ categories: { [category]: checked } })
    else setPendingCategories(previous => ({ ...previous, [category]: checked }))
  }

  if (!settings && !error) return null
  return (
    <BrowserPushSection>
      <p>Choose which Inbox alerts this browser receives when Taskboard is closed.</p>
      {settings?.categories && <fieldset className="settings-preference" disabled={saving}>
        <legend>Alert categories</legend>
        {alertCategories.map(([category, label]) => (
          <label key={category} className="browser-push-preference">
            <input type="checkbox"
              checked={pendingCategories[category] ?? settings.categories[category] === true}
              onChange={event => changeCategory(category, event.currentTarget.checked)} />
            {label}
          </label>
        ))}
      </fieldset>}
      {typeof settings?.include_details === 'boolean' && <>
        <label className="browser-push-preference">
          <input type="checkbox" checked={settings.enrollment ? settings.include_details === true : includeDetails}
            aria-describedby={detailsHelp} disabled={saving} onChange={event => changeDetails(event.target.checked)} />
          Include request details
        </label>
        <p id={detailsHelp}>The ticket title and request text may appear on your lock screen.</p>
      </>}
      {settings && <button type="button" disabled={saving} onClick={settings.enrollment ? disable : enable}>
        {settings.enrollment ? 'Turn off on this browser' : 'Enable on this browser'}
      </button>}
      {error && <p role="alert">{error}</p>}
    </BrowserPushSection>
  )
}

export default function BrowserPush() {
  if (typeof window === 'undefined') return null
  if ('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window) return <Enrollment />
  return (
    <BrowserPushSection>
      <p>Use a browser that supports Web Push. On iPhone or iPad, add Taskboard to the Home Screen and open it there.</p>
    </BrowserPushSection>
  )
}
