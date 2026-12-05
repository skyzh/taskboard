import React, { createContext, useContext, useLayoutEffect } from 'react'
import { boardLinkLocation } from './boardRoutes.js'

export const BoardLocation = createContext(null)
export const ContentTitle = createContext(null)

export function useBoardLocation() {
  return useContext(BoardLocation)
}

export function useBoardNavigation() {
  return useBoardLocation()?.navigate
}

export function useContentTitle(title) {
  const setTitle = useContext(ContentTitle)
  useLayoutEffect(() => {
    if (!title || !setTitle) return
    setTitle(title)
    return () => setTitle(null)
  }, [title, setTitle])
}

export function BoardLink(props) {
  const { href, ...attributes } = props
  const board = useBoardLocation()
  const to = board && attributes.download == null && boardLinkLocation(href, board.base, board.location)
  if (to) {
    const Link = board.link
    const ticket = /^#task-/.test(href) ? href.split('?', 1)[0] : undefined
    return <Link to={to} data-ticket-fragment={ticket} {...attributes} />
  }
  return <a {...props} />
}

export function NavigationLink({ className, ...props }) {
  return <BoardLink {...props} className={className ? `navigation-link ${className}` : 'navigation-link'} />
}

export function NavigationLabel({ children }) {
  return <span className="navigation-label">
    <span aria-hidden="true" className="navigation-label-size">{children}</span>
    <span>{children}</span>
  </span>
}

export function BackLink({ className, children, ...props }) {
  return <NavigationLink {...props} className={className ? `back-navigation-link ${className}` : 'back-navigation-link'}>
    <NavigationLabel>{children}</NavigationLabel>
  </NavigationLink>
}
