import { useSyncExternalStore } from 'react'

const key = 'taskboard.knowledge.relationships'
let sessionValue = false

function getPreference() {
  try {
    return window.localStorage.getItem(key) === 'true'
  } catch {
    return sessionValue
  }
}

function subscribe(listener) {
  function handleStorage(event) {
    if (event.key === null || event.key === key) listener()
  }
  window.addEventListener('storage', handleStorage)
  window.addEventListener(key, listener)
  return () => {
    window.removeEventListener('storage', handleStorage)
    window.removeEventListener(key, listener)
  }
}

export function useKnowledgeGraphPreference() {
  return useSyncExternalStore(subscribe, getPreference, () => false)
}

export function setKnowledgeGraphPreference(enabled) {
  sessionValue = enabled
  try {
    if (enabled) window.localStorage.setItem(key, 'true')
    else window.localStorage.removeItem(key)
  } catch {
    // Keep the preference in this tab when storage is unavailable.
  }
  window.dispatchEvent(new Event(key))
}
