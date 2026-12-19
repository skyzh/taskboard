import { useMemo, useState } from 'react'

export function usePersonalOption(name, viewer, defaultEnabled = false) {
  const key = 'tasks-board.option.' + name + '.' + (viewer ?? 'public')
  const [choice, setChoice] = useState(null)
  const enabled = useMemo(() => {
    if (choice?.key === key) return choice.value
    try {
      const saved = window.localStorage.getItem(key)
      return saved === null ? defaultEnabled : saved === 'true'
    } catch {
      return defaultEnabled
    }
  }, [key, choice, defaultEnabled])
  function choose(value) {
    setChoice({ key, value })
    try {
      window.localStorage.setItem(key, String(value))
    } catch {
      // The selection remains available until reload.
    }
  }
  return { enabled, choose }
}
