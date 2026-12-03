import { createContext, useContext, useEffect } from 'react'

export const PageRefreshRegistration = createContext(null)

export function useTrackPageRefresh(refreshing) {
  const setCount = useContext(PageRefreshRegistration)
  const pending = Boolean(refreshing)
  useEffect(() => {
    if (!pending || !setCount) return
    setCount(count => count + 1)
    return () => setCount(count => count - 1)
  }, [pending, setCount])
}
