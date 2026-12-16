import { useMemo, useState } from 'react'

export function usePersonalOption(name, viewer) {
  const key = 'tasks-board.option.' + name + '.' + (viewer ?? 'public')
  const [choice, setChoice] = useState(null)
  const enabled = useMemo(() => {
    if (choice?.key === key) return choice.value
    try {
      return window.localStorage.getItem(key) === 'true'
    } catch {
      return false
    }
  }, [key, choice])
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
