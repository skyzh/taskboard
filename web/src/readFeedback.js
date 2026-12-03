import { createContext, useContext, useEffect } from 'react'

export const PageRefreshRegistration = createContext(null)

export function useTrackPageRefresh(pending, hasContent) {
  const setCount = useContext(PageRefreshRegistration)
  const phase = hasContent ? 'refreshing' : 'loading'
  useEffect(() => {
    if (!pending || !setCount) return
    setCount(count => ({ ...count, [phase]: count[phase] + 1 }))
    return () => setCount(count => ({ ...count, [phase]: count[phase] - 1 }))
  }, [pending, phase, setCount])
}
