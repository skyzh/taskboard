import { useEffect, useLayoutEffect, useMemo, useState } from 'react'

const storageKey = 'tasks-board.theme'
const darkQuery = '(prefers-color-scheme: dark)'

function explicitTheme(value) {
  return value === 'day' || value === 'night' ? value : ''
}

export function effectiveTheme(preference, systemDark) {
  return explicitTheme(preference) || (systemDark ? 'night' : 'day')
}

export function useTheme() {
  const [preference, setPreference] = useState(() => explicitTheme(document.documentElement.dataset.theme))
  const [systemDark, setSystemDark] = useState(() => window.matchMedia(darkQuery).matches)
  const mode = effectiveTheme(preference, systemDark)

  useEffect(() => {
    const query = window.matchMedia(darkQuery)
    const update = () => setSystemDark(query.matches)
    query.addEventListener('change', update)
    update()
    return () => query.removeEventListener('change', update)
  }, [])

  useLayoutEffect(() => {
    const root = document.documentElement
    if (preference) root.dataset.theme = preference
    else delete root.dataset.theme
    root.dataset.colorScheme = mode === 'night' ? 'dark' : 'light'
  }, [mode, preference])

  function chooseTheme(value) {
    const explicit = explicitTheme(value)
    setPreference(explicit)
    try {
      if (explicit) window.localStorage.setItem(storageKey, explicit)
      else window.localStorage.removeItem(storageKey)
    } catch {
      // The selection still applies to the current page.
    }
  }

  return { mode, preference, chooseTheme }
}

export const projectColors = [
  ['', 'Default'], ['ocean', 'Ocean'], ['teal', 'Teal'], ['forest', 'Forest'], ['olive', 'Olive'],
  ['amber', 'Amber'], ['rust', 'Rust'], ['berry', 'Berry'], ['violet', 'Violet'], ['slate', 'Slate'],
]

export function projectColor(value) {
  return projectColors.some(([id]) => id === value) ? value : ''
}

export function useProjectColor(project) {
  const [choices, setChoices] = useState({})
  const key = project && `tasks-board.project-color.${project}`
  const saved = useMemo(() => {
    if (!key) return ''
    try {
      return projectColor(window.localStorage.getItem(key))
    } catch {
      return ''
    }
  }, [key])
  const color = choices[key] ?? saved

  useLayoutEffect(() => {
    const root = document.documentElement
    if (color) root.dataset.projectColor = color
    return () => { delete root.dataset.projectColor }
  }, [color])

  function choose(value) {
    const next = projectColor(value)
    setChoices(previous => ({ ...previous, [key]: next }))
    try {
      if (next) window.localStorage.setItem(key, next)
      else window.localStorage.removeItem(key)
    } catch {
      // Keep each project's selection for this page even when storage is unavailable.
    }
  }

  return project ? { project, color, choose } : null
}
