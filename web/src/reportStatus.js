import { matchesDri } from './driGroups.js'

function timedRow(item, kind, label, at, schedule) {
  const time = Date.parse(at)
  return { item, kind, label, at, schedule, time: Number.isFinite(time) ? time : Infinity,
    owner: kind === 'task' ? item.dri : kind === 'history' ? item.actor : item.owner }
}

export function completionParent(task) {
  if (task.state === 'parked') return task.context?.readiness?.source_key
  if (task.state !== 'waiting' || task.wait_trigger?.kind !== 'done') return
  const source = task.blockers?.tickets?.[0]
  return source?.key || (source?.id ? 'T-' + source.id : undefined)
}

export function timeline(tasks, goals, schedules, now, outcomes = []) {
  const rows = outcomes.slice(0, 10).map(event =>
    timedRow(event, 'history', event.action === 'done' ? 'Done' : 'Decided', event.at))
  const runs = [...(schedules?.recurring || []), ...(schedules?.project_maintenance || []), schedules?.maintenance?.schedule]
    .filter(schedule => schedule?.state === 'active' && Number.isFinite(Date.parse(schedule.next_at)))
  const nextRuns = new Map(runs.filter(run => run.ticket).map(run => [run.ticket, run]))
  const parked = new Set()
  for (const task of tasks) {
    if (task.state === 'in_progress') {
      const reported = task.reported_progress?.at
      const useReport = reported && (!task.at || Date.parse(reported) >= Date.parse(task.at))
      rows.push({ ...timedRow(task, 'task', useReport ? 'Reported' : 'Updated', useReport ? reported : task.at), current: true })
    } else if (task.state === 'ready') {
      rows.push({ ...timedRow(task, 'task', 'Ready', task.at), time: now })
    } else if (task.state === 'human_review') {
      rows.push(timedRow(task, 'task', 'Decision', task.at))
    } else if (['waiting', 'parked'].includes(task.state)) {
      const at = task.context?.defer_until || task.context?.review_after
      const timed = Number.isFinite(Date.parse(at))
      // The visible schedule already supplies the ticket link, cadence and next run.
      const run = nextRuns.get(task.key)
      if (task.state === 'parked' && run &&
        (timed ? Date.parse(run.next_at) === Date.parse(at) : !task.context?.readiness)) {
        parked.add(run)
        continue
      }
      if (task.state === 'waiting' && !timed) {
        const start = Date.parse(task.waiting_since)
        rows.push({ ...timedRow(task, 'task', 'Waiting', task.waiting_since), time: now,
          waitStart: Number.isFinite(start) ? start : Infinity })
      } else {
        const label = task.state === 'waiting' ? 'Recheck' : completionParent(task) ? 'Review after done' : timed ? 'Recheck once'
          : task.context?.readiness ? 'On change' : schedules ? 'No recheck' : 'Schedule unknown'
        rows.push(timedRow(task, 'task', label, at))
      }
    }
  }
  for (const goal of goals) {
    if (goal.state !== 'open') continue
    if (!goal.schedules?.length && goal.first_review_at) {
      rows.push(timedRow(goal, 'goal', 'Goal review', goal.first_review_at))
    }
    for (const schedule of goal.schedules || []) {
      if (schedule.state !== 'active' || !schedule.next_at) continue
      rows.push(timedRow(goal, 'goal', schedule.action === 'review' ? 'Goal review' : 'Goal advance', schedule.next_at, schedule))
    }
  }
  for (const run of runs) {
    const row = timedRow(run, 'schedule', 'Scheduled run', run.next_at, run)
    if (parked.has(run)) row.parkedKey = run.ticket
    rows.push(row)
  }
  // A parent run is a chance to review the dependency, never a release time.
  const byTicket = new Map()
  for (const row of rows) {
    if (!['schedule', 'goal'].includes(row.kind) || !row.item.ticket) continue
    if (row.time < (byTicket.get(row.item.ticket)?.time ?? Infinity)) byTicket.set(row.item.ticket, row)
  }
  // Select the earliest run by its actual date before pinning due reviews at Now.
  for (const row of rows) {
    if (row.kind === 'goal' && row.label === 'Goal review' && row.time <= now) {
      row.dueReview = true
      row.time = now
    }
  }
  for (const row of rows) {
    if (row.kind !== 'task') continue
    const parent = completionParent(row.item)
    const run = byTicket.get(parent)
    if (!run) continue
    if (row.waitStart == null && Number.isFinite(row.time)) row.recheckAt = row.at
    if (Date.parse(row.recheckAt) === Date.parse(run.at)) delete row.recheckAt
    delete row.waitStart
    row.scheduledParent = parent
    if (run.dueReview) row.dueReview = true
    row.time = run.time
    row.at = run.at
  }
  const rank = row => row.current && row.time === now ? -1 : row.waitStart != null ? 3 : row.dueReview ? 2 : row.kind !== 'task' ? 0
    : row.item.state === 'ready' ? 2 : row.item.state === 'human_review' ? 1 : 0
  rows.sort((a, b) => {
    if (a.waitStart != null && b.waitStart != null) {
      return a.waitStart - b.waitStart || String(a.item.key).localeCompare(b.item.key, 'en', { numeric: true })
    }
    return a.time - b.time || rank(a) - rank(b) || Number(!!a.scheduledParent) - Number(!!b.scheduledParent)
  })
  return rows
}

export function visibleTimeline(rows, now, { history, stale, owners }, lines, project) {
  const tail = []
  const visible = rows.filter(row => {
    if (owners.length) {
      const { item } = row
      const scope = item.project || (item.task_key || item.ticket || item.key)?.split('-')[0] || project
      if (!owners.some(value => matchesDri(value, lines, row.owner, scope))) return false
    }
    if (row.kind === 'history') return history
    if (row.kind !== 'task') return true
    const since = row.item.state === 'ready' ? Date.parse(row.item.at)
      : row.item.state === 'in_progress' ? Date.parse(row.item.reported_progress?.at) : row.waitStart
    if (!Number.isFinite(since) || now - since < 3 * 3_600_000) return true
    if (!stale) return false
    if (row.waitStart == null) return true
    tail.push({ ...row, staleWait: true })
    return false
  })
  return visible.concat(tail)
}

export function groupTimelineRows(filtered, waitsExpanded, readyExpanded) {
  const waits = filtered.filter(row => row.waitStart != null && !row.staleWait)
  const ready = filtered.filter(row => row.kind === 'task' && row.item.state === 'ready')
  const hidden = new Set([
    ...(!waitsExpanded ? waits.slice(3) : []),
    ...(!readyExpanded ? ready.slice(3) : []),
  ])
  const rows = hidden.size ? filtered.filter(row => !hidden.has(row)) : filtered
  return { rows, waits, ready, hidden }
}

// Progress IDs are ledger event IDs. A late response or temporarily missing
// report must not lower the watermark and cause the next poll to replay it.
export function advanceProgress(previous, report) {
  if (!Number.isInteger(report?.id) || !Number.isFinite(Date.parse(report.at))) return previous
  if (previous && (report.id <= previous.id || Date.parse(report.at) < Date.parse(previous.at))) return previous
  return report
}

// Transfer a live row only to a new completion. A reopen must never take
// focus away from an existing event, even when the task key is identical.
export function timelinePair(open, history, previous) {
  const tasks = new Map()
  const events = new Map()
  const generation = (previous?.generation ?? 0) + 1
  for (const task of open?.items || []) {
    tasks.set(task.key, previous?.tasks.get(task.key) ?? `task:${task.key}:${generation}`)
  }
  const claimed = new Set(tasks.keys())
  for (const event of history?.items || []) {
    const key = event.task_key
    let identity = previous?.events.get(event.id)
    if (!identity && event.action === 'done' && !claimed.has(key)) {
      identity = previous?.tasks.get(key)
      claimed.add(key)
    }
    events.set(event.id, identity ?? 'event:' + event.id)
  }
  return { open, history, tasks, events, generation }
}

export function activitySlots(marks, now, page) {
  const recent = marks.filter(mark => Date.parse(mark.at) >= now - 300_000)
  if (recent.length <= 3) return recent
  // Start with the newest three. Overlap the oldest page to keep all three slots occupied.
  const start = Math.max(0, recent.length - 3 * (1 + page % Math.ceil(recent.length / 3)))
  return recent.slice(start, start + 3)
}
