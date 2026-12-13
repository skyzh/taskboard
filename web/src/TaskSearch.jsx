import React, { useEffect, useId, useRef, useState } from 'react'
import { BoardLink, useBoardLocation, useBoardNavigation } from './BoardNavigation.jsx'
import { boardLinkLocation } from './boardRoutes.js'
import { Search } from 'lucide-react'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { actions, eventHref, LoadMore, profileName, ResourceStatus, TaskLink, taskHref, TaskPriority, Timestamp } from './shared.jsx'
import { entryHref } from './Knowledge.jsx'
import { MarkdownInline } from './Markdown.jsx'
import ProjectPicker from './ProjectPicker.jsx'
import { TaskRows } from './WorkRow.jsx'
import { projectFilters, projectHref } from './projectScope.js'
import { rankSearchHits, searchHref, searchTypes, ticketSearchParams } from './searchRoutes.js'
import { matchesBoardShortcut } from './shortcuts.js'

export function TaskSearch({ query, fragment, typed, type, project, ticket, activityType }) {
  const navigate = useBoardNavigation()
  const label = typed ? 'Search Taskboard' : 'Search tasks'
  const [draft, setDraft] = useState(query)
  const [openedOn, setOpenedOn] = useState(null)
  const expanded = openedOn === fragment
  if (openedOn !== null && !expanded) {
    setOpenedOn(null)
    setDraft(query)
  }
  const formId = useId()
  const listId = `${formId}-matches`
  const [suggesting, setSuggesting] = useState(false)
  const [active, setActive] = useState(-1)
  const [debounced, setDebounced] = useState('')
  const suggestionType = typed && (!type || type === 'knowledge') ? type || 'all' : undefined
  const needle = suggesting && (!type || type === 'ticket' || suggestionType === 'knowledge') ? draft.trim() : ''
  useEffect(() => {
    if (needle.length < 2) return
    const timer = window.setTimeout(() => setDebounced(needle), 180)
    return () => window.clearTimeout(timer)
  }, [needle])
  const suggestions = useResource(needle.length >= 2 && needle === debounced
    ? queryPath('/tasks/suggestions', {
      q: needle, type: suggestionType, ...projectFilters(project === 'all' ? undefined : project),
    }) : null)
  const matches = suggestions.data?.items || []
  const activeMatch = matches[active]
  const matchKind = suggestionType === 'knowledge' ? 'Knowledge entries' : 'tickets'
  const matchLabel = suggestionType === 'all' ? 'tickets and Knowledge entries' : matchKind
  const emptyLabel = suggestionType === 'all' ? 'tickets or Knowledge entries' : matchKind

  function hideSuggestions() {
    setSuggesting(false)
    setActive(-1)
  }

  function suggestionHref(match) {
    if (match.type === 'knowledge') return projectHref(entryHref(match.key), project, { replace: true })
    const context = ticketSearchParams({ query: needle, type, project: typed ? project || 'all' : undefined })
    return `${taskHref(match.id, match.key)}?${context}`
  }

  const form = useRef(null)
  const toggle = useRef(null)
  const input = useRef(null)
  useEffect(() => {
    setDraft(query)
    setSuggesting(false)
    setActive(-1)
  }, [fragment, query])
  useEffect(() => {
    if (expanded) input.current?.focus()
  }, [expanded])
  useEffect(() => {
    function searchShortcut(event) {
      if (!matchesBoardShortcut(event, 'KeyS')) return
      event.preventDefault()
      if (!expanded && toggle.current.getClientRects().length) setOpenedOn(fragment)
      else input.current.focus()
    }
    window.addEventListener('keydown', searchShortcut)
    return () => window.removeEventListener('keydown', searchShortcut)
  }, [expanded, fragment])

  useEffect(() => {
    if (!suggesting) return
    function dismissOutside(event) {
      if (!form.current?.contains(event.target)) hideSuggestions()
    }
    document.addEventListener('pointerdown', dismissOutside, true)
    return () => document.removeEventListener('pointerdown', dismissOutside, true)
  }, [suggesting])

  function closeSearch() {
    setOpenedOn(null)
    toggle.current?.focus()
  }

  function openSuggestion(match) {
    const href = suggestionHref(match)
    hideSuggestions()
    if (expanded) closeSearch()
    navigate(href)
  }

  function dismissSearch() {
    hideSuggestions()
    setDraft(query)
    closeSearch()
  }

  function submit(event) {
    event.preventDefault()
    const search = draft.trim()
    if (search || type === 'activity') {
      hideSuggestions()
      setDraft(search)
      if (expanded) closeSearch()
      navigate(searchHref({ query: search, type, project: typed ? project || 'all' : undefined, ticket, activityType }))
    }
  }

  function searchKey(event) {
    if (event.nativeEvent.isComposing) return
    if (event.key === 'Escape' && (suggesting || expanded)) {
      event.preventDefault()
      if (suggesting) hideSuggestions()
      else dismissSearch()
    } else if (event.target === input.current && matches.length) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault()
        setActive(index => event.key === 'ArrowDown' ? Math.min(index + 1, matches.length - 1) : Math.max(index - 1, -1))
      } else if (event.key === 'Enter' && activeMatch) {
        event.preventDefault()
        openSuggestion(activeMatch)
      }
    }
  }

  return (
    <>
      <button ref={toggle} type="button" className="task-search-toggle" aria-label={label}
        aria-keyshortcuts="Alt+Shift+S" aria-expanded={expanded} aria-controls={formId}
        onClick={expanded ? dismissSearch : () => setOpenedOn(fragment)}>
        <Search size={19} aria-hidden="true" focusable="false" />
      </button>
      <form ref={form} id={formId} className="task-search" role="search" onSubmit={submit}
        data-expanded={expanded} data-reload-blocked={draft !== query} onKeyDown={searchKey}
        onBlur={event => {
          if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) hideSuggestions()
        }}>
        <input ref={input} type="search" role="combobox" aria-label={label} aria-keyshortcuts="Alt+Shift+S"
          aria-autocomplete="list"
          aria-expanded={matches.length > 0} aria-controls={matches.length > 0 ? listId : undefined}
          aria-activedescendant={activeMatch ? `${listId}-${active}` : undefined}
          placeholder={label} maxLength={160} required={type !== 'activity'} value={draft}
          onChange={event => {
            setDraft(event.target.value)
            setSuggesting(true)
            setActive(-1)
          }} />
        <button type="submit">Search</button>
        {matches.length > 0 && (
          <ul id={listId} className="search-suggestions" role="listbox" aria-label={`Matching ${matchLabel}`}>
            {matches.map((match, index) => (
              <li key={`${match.type || 'ticket'}:${match.id}`} role="presentation">
                <BoardLink id={`${listId}-${index}`} role="option" aria-selected={index === active} tabIndex={-1}
                  href={suggestionHref(match)}
                  onClick={event => {
                    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
                    event.preventDefault()
                    openSuggestion(match)
                  }}>
                  <span className="ticket-id">
                    {suggestionType === 'all' && match.type === 'knowledge' && 'Knowledge '}{match.key}
                  </span> <MarkdownInline text={match.title} links={false} />
                </BoardLink>
              </li>
            ))}
          </ul>
        )}
        {suggestions.data?.items.length === 0 && (
          <p className="search-suggestions" role="status">No matching {emptyLabel}.</p>
        )}
      </form>
    </>
  )
}

export function LegacySearchResults({ query }) {
  const page = useLoadedPages('/tasks', { q: query, scope: 'all' })
  const items = page.data?.items
  const checksSuggestions = items?.length === 0 && query.length >= 2
  const suggestions = useResource(checksSuggestions
    ? queryPath('/tasks/suggestions', { q: query, scope: 'all' }) : null, undefined, { retryOnRecovery: false })
  const matches = suggestions.data?.items || []

  return (
    <section className="search-results" aria-labelledby="search-results">
      <div className="page-heading">
        <h1 id="search-results">Results for “{query}”</h1>
      </div>
      <ResourceStatus resource={page} label="search results" />
      {checksSuggestions && <ResourceStatus resource={suggestions} label="suggested matches" />}
      {items?.length === 0 && (!checksSuggestions || suggestions.data) && matches.length === 0 && (
        <p className="section-message" role="status">No tasks match your search.</p>
      )}
      {matches.length > 0 && (
        <section aria-labelledby="suggested-results">
          <h2 id="suggested-results">Suggested matches</h2>
          <ul className="task-rows">
            {matches.map(match => (
              <li key={match.id}><TaskLink id={match.id} reference={match.key} title={match.title} searchQuery={query} /></li>
            ))}
          </ul>
        </section>
      )}
      <TaskRows items={items} label="Matching tasks" searchQuery={query} />
      <LoadMore page={page} label="search results" />
    </section>
  )
}

function resultHref(hit, search, board) {
  const exact = board?.base && boardLinkLocation(hit.url, board.base, board.location)
  if (exact && hit.type !== 'ticket') return hit.url
  if (exact) {
    const url = new URL(hit.url, board.base)
    for (const [key, value] of ticketSearchParams(search)) url.searchParams.set(key, value)
    return url.href
  }
  // Server links can use a canonical hostname while the browser is on another mount.
  return hit.type === 'activity' ? eventHref(hit.id)
    : hit.type === 'knowledge' ? entryHref(hit.key)
      : `${taskHref(undefined, hit.key)}?${ticketSearchParams(search)}`
}

function SearchHit({ hit, search }) {
  const board = useBoardLocation()
  const metaId = useId()
  return (
    <li className="search-hit" data-search-ref={hit.ref}>
      <p id={metaId} className="search-hit-meta">
        <span>{searchTypes[hit.type]}</span>
        <span className="ticket-id">{hit.key}</span>
        {hit.type === 'ticket' && hit.priority != null && <TaskPriority priority={hit.priority} short visuallyHideNormal />}
        {hit.type === 'activity' && <>
          <span>{hit.label || `Event ${hit.id}`}</span>
          {hit.actor_profile && <span>{profileName(hit.actor, hit.actor_profile)}</span>}
          {hit.at && <Timestamp at={hit.at} />}
        </>}
      </p>
      <h2><BoardLink href={resultHref(hit, search, board)} aria-describedby={metaId}>{hit.title}</BoardLink></h2>
      {hit.snippet?.length > 0 && <p className="search-hit-snippet">
        {hit.snippet.map(({ text, match }, index) => match
          ? <mark key={index}>{text}</mark> : <React.Fragment key={index}>{text}</React.Fragment>)}
      </p>}
    </li>
  )
}

const searchPage = { limit: 10 }

function SearchMatches({ search }) {
  const { query, type, project, ticket, activityType } = search
  const filters = { q: query, ...projectFilters(project === 'all' ? undefined : project) }
  const typedFilters = { ...filters, include_rank: !type ? 'true' : undefined }
  const path = query ? '/search' : null
  // Keep results stable while the viewer works through the current search.
  const ticketPage = useLoadedPages(!type || type === 'ticket' ? path : null,
    { ...typedFilters, type: 'ticket' }, undefined, searchPage)
  const knowledge = useLoadedPages(!type || type === 'knowledge' ? path : null,
    { ...typedFilters, type: 'knowledge' }, undefined, searchPage)
  const activity = useLoadedPages(!type || type === 'activity' ? '/search' : null, {
    ...typedFilters, type: 'activity', ticket, activity_type: activityType,
    ...(type === 'activity' && { q: undefined, text_contains: query }),
  }, undefined, searchPage)
  const pages = { ticket: ticketPage, knowledge, activity }
  const kinds = type ? [type] : ['ticket', 'knowledge', 'activity']
  const selected = kinds.map(kind => pages[kind])
  const pending = selected.some(page => page.pending)
  const ticketPending = !type && pages.ticket.pending && !pages.ticket.data && !pages.ticket.retryError
  const available = ticketPending ? [pages.ticket] : selected
  const hits = new Map(available.flatMap(page => (page.data?.items || []).map(hit => [hit.ref, hit])))
  const items = type ? [...hits.values()] : rankSearchHits(hits.values())
  const allEmpty = selected.every(page => page.data?.items.length === 0 && !page.error) && !pending
  const checksSuggestions = allEmpty && (!type || type === 'ticket') && query.length >= 2
  const suggestions = useResource(checksSuggestions
    ? queryPath('/tasks/suggestions', filters) : null, undefined, { retryOnRecovery: false })
  const matches = suggestions.data?.items || []
  const empty = allEmpty && (!checksSuggestions || suggestions.data?.items.length === 0)

  const continuation = {
    data: { next_cursor: selected.some(page => page.data?.next_cursor != null) || null },
    pending,
    loadingMore: selected.some(page => page.loadingMore),
    appended: selected.some(page => page.appended),
    finished: selected.some(page => page.finished),
    moreError: selected.find(page => page.moreError)?.moreError,
    retryMoreError: selected.find(page => page.retryMoreError)?.retryMoreError,
    loadMore: () => selected.forEach(page => page.loadMore?.()),
    retry: () => selected.forEach(page => { if (page.moreError) page.retry() }),
  }

  return <>
    {items.length > 0 && <ul className="search-hits" role="list" aria-label="Search results">
      {items.map(hit => <SearchHit key={hit.ref} hit={hit} search={search} />)}
    </ul>}
    {kinds.map(kind => <ResourceStatus key={kind} resource={pages[kind]} label={`${kind} results`} />)}
    {checksSuggestions && <ResourceStatus resource={suggestions} label="suggested tickets" />}
    {empty && <p className="section-message" role="status">No results match your search.</p>}
    {matches.length > 0 && <section aria-labelledby="suggested-tickets">
      <h2 id="suggested-tickets">Suggested tickets</h2>
      <ul className="task-rows">
        {matches.map(match => <li key={match.id}>
          <BoardLink href={`${taskHref(match.id, match.key)}?${ticketSearchParams(search)}`}>
            <span className="ticket-id">{match.key}</span> <MarkdownInline text={match.title} links={false} />
          </BoardLink>
        </li>)}
      </ul>
    </section>}
    <LoadMore page={continuation} label="search results" />
  </>
}

function ActivitySearchFilters({ search }) {
  const navigate = useBoardNavigation()
  function submit(event) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    navigate(searchHref({
      ...search, query: fields.get('query').trim(), ticket: fields.get('ticket').trim(),
      activityType: fields.get('activityType'),
    }))
  }
  return (
    <form className="search-filters activity-search-filters" onSubmit={submit} aria-label="Activity filters">
      <label>Ticket <input name="ticket" defaultValue={search.ticket} maxLength={32} /></label>
      <label>Activity type
        <select name="activityType" defaultValue={search.activityType}>
          <option value="">All actions</option>
          <option value="decision_answered">Decision answered</option>
          {Object.entries(actions).filter(([value]) => value !== 'decide')
            .map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label>Text contains <input name="query" type="search" defaultValue={search.query} maxLength={160} /></label>
      <button type="submit">Apply filters</button>
    </form>
  )
}

export function SearchResults({ query, type, project, projects, ticket, activityType, viewerId }) {
  const navigate = useBoardNavigation()
  const search = { query, type, project, ticket, activityType }
  const hasFilters = query || (type === 'activity' && (ticket || activityType))

  return (
    <section className="search-results" aria-labelledby="search-results">
      <div className="page-heading">
        <h1 id="search-results">{query ? `Results for “${query}”` : 'Search'}</h1>
      </div>
      <div className="search-filters" role="group" aria-label="Search filters">
        <select aria-label="Result type" value={type}
          onChange={event => navigate(searchHref({ ...search, type: event.target.value }))}>
          <option value="">All types</option>
          <option value="ticket">Tickets</option>
          <option value="knowledge">Knowledge</option>
          <option value="activity">Activity</option>
        </select>
        {projects && <ProjectPicker projects={projects} value={project} allProjects
          onChange={value => navigate(searchHref({ ...search, project: value }))} />}
      </div>
      {type === 'activity' && <ActivitySearchFilters key={JSON.stringify([query, ticket, activityType])} search={search} />}
      {hasFilters ?
        <SearchMatches key={viewerId} search={search} />
        : <p className="section-message">{type === 'activity' ? 'Choose an Activity filter to search.' : 'Enter a search term above.'}</p>}
    </section>
  )
}
