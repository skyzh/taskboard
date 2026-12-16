import React, { useEffect, useRef, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { useLoadedPages } from './data.js'
import { LoadMore, ResourceStatus, states } from './shared.jsx'
import { TaskRows } from './WorkRow.jsx'
import './kanban.css'

const columns = ['ready', 'in_progress', 'human_review', 'waiting', 'parked', 'done']
const phoneQuery = '(max-width: 48rem)'

function usePhoneLayout() {
  const [phone, setPhone] = useState(() => window.matchMedia(phoneQuery).matches)
  useEffect(() => {
    const media = window.matchMedia(phoneQuery)
    const synchronize = () => setPhone(media.matches)
    synchronize()
    media.addEventListener('change', synchronize)
    return () => media.removeEventListener('change', synchronize)
  }, [])
  return phone
}

function KanbanColumn({ state, count, filters, project, allProjects, revision, navigation, onPage, onOpenTicket }) {
  const page = useLoadedPages('/tasks', {
    ...(allProjects ? { scope: 'all' } : { project }),
    state, dri: filters.dri, dri_group: filters.dri_group, unassigned: filters.unassigned, waiting_on: filters.waiting_on, tag: filters.tag,
    open_for_feedback: filters.open_for_feedback,
    ...(filters.hide_requests && { hide_requests: true }),
    order: state === 'ready' ? 'priority' : undefined,
  }, revision, { rememberedNavigation: navigation })
  const items = page.data?.items
  useEffect(() => {
    onPage(state, { project, items: items || [], pending: page.pending })
  }, [items, onPage, page.pending, project, state])

  const title = states[state]
  const label = `tasks marked “${title}”`
  const headingId = 'kanban-' + state
  return (
    <section className="kanban-column" aria-labelledby={headingId}>
      <h3 id={headingId} tabIndex={-1}>{title}{count != null && <span className="kanban-count"> ({count})</span>}</h3>
      <div className="kanban-lane" role="group" aria-label={label} tabIndex={items?.length ? 0 : undefined}>
        <ResourceStatus resource={page} label={label} />
        {items?.length === 0 && <p className="section-message" role="status">No matching tasks.</p>}
        <TaskRows items={items} label={label} showStatus={false} onClickCapture={event => onOpenTicket?.(event, state)} />
        <LoadMore page={page} label={label} />
      </div>
    </section>
  )
}

function scrollColumns(event) {
  if (event.target !== event.currentTarget || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  const region = event.currentTarget
  if (region.scrollWidth <= region.clientWidth) return
  event.preventDefault()
  region.scrollLeft += event.key === 'ArrowLeft' ? -40 : 40
}

export default function Kanban({ filters, project, allProjects, revision, closedAvailable, phoneColumn, setPhoneColumn,
  counts, navigation, pages, onPage, onOpenTicket, returnColumn, onReturn }) {
  const phone = usePhoneLayout()
  const board = useRef(null)
  const availableColumns = closedAvailable ? [...columns, 'closed'] : columns
  const chosenState = filters.state || (phone ? phoneColumn : null)
  const shown = chosenState ? [chosenState] : availableColumns
  const settled = shown.every(state => pages?.[state] && !pages[state].pending)
  useEffect(() => {
    if (!returnColumn || !settled || !board.current) return
    const fallback = board.current.querySelector(`#kanban-${returnColumn}`) || board.current.querySelector('h3')
    onReturn(board.current, fallback)
  }, [onReturn, returnColumn, settled])
  return (
    <>
      {phone && !filters.state && (
        <label className="kanban-column-picker">
          Kanban column
          <span className="embedded-picker">
            <select value={phoneColumn} onChange={event => setPhoneColumn(event.target.value)}>
              {availableColumns.map(state => <option key={state} value={state}>{states[state]}</option>)}
            </select>
            <ChevronDown size={14} aria-hidden="true" focusable="false" />
          </span>
        </label>
      )}
      <div ref={board} className={chosenState ? 'kanban-columns' : 'kanban-columns multiple'}
        role={chosenState ? undefined : 'region'} aria-label={chosenState ? undefined : 'Kanban columns'}
        tabIndex={chosenState ? undefined : 0} onKeyDown={chosenState ? undefined : scrollColumns}>
        {shown.map(state => (
          <KanbanColumn key={state} state={state} count={phone && chosenState ? counts?.[state] : undefined}
            filters={filters} project={project} allProjects={allProjects}
            revision={revision} navigation={navigation} onPage={onPage}
            onOpenTicket={onOpenTicket} />
        ))}
      </div>
    </>
  )
}
