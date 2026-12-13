function timedRow(item, kind, label, at) {
  const time = Date.parse(at)
  return { item, kind, label, at, time: Number.isFinite(time) ? time : Infinity,
    owner: kind === 'task' ? item.dri : item.owner }
}

export function timeline(tasks, goals, schedules, now, outcomes = []) {
  const rows = outcomes.slice(0, 10).map(event =>
    timedRow(event, 'history', event.action === 'done' ? 'Done' : 'Decided', event.at))
  for (const task of tasks) {
    if (task.state === 'in_progress') {
      const reported = task.reported_progress?.at
      const useReport = reported && Date.parse(reported) >= Date.parse(task.at)
      rows.push(timedRow(task, 'task', useReport ? 'Reported' : 'Updated', useReport ? reported : task.at))
    } else if (task.state === 'ready') {
      rows.push(timedRow(task, 'task', 'Ready', new Date(now).toISOString()))
    } else if (['waiting', 'parked', 'human_review'].includes(task.state)) {
      rows.push(timedRow(task, 'task', 'Recheck', task.context?.defer_until || task.context?.review_after))
    }
  }
  for (const goal of goals) {
    if (goal.state !== 'open') continue
    if (!goal.schedules?.length && goal.first_review_at) {
      rows.push(timedRow(goal, 'goal', 'Goal review', goal.first_review_at))
    }
    for (const schedule of goal.schedules || []) {
      if (schedule.state !== 'active' || !schedule.next_at) continue
      rows.push(timedRow(goal, 'goal', schedule.action === 'review' ? 'Goal review' : 'Goal advance', schedule.next_at))
    }
  }
  const maintenance = schedules.maintenance?.schedule
  for (const schedule of [...(schedules.recurring || []), ...(schedules.project_maintenance || []), maintenance]) {
    if (schedule?.state === 'active' && schedule.next_at) {
      rows.push(timedRow(schedule, 'schedule', 'Scheduled run', schedule.next_at))
    }
  }
  rows.sort((a, b) => a.time - b.time)
  const upcoming = new Set()
  for (const row of rows) {
    if (row.time <= now || !Number.isFinite(row.time) || !row.owner || upcoming.has(row.owner)) continue
    row.next = true
    upcoming.add(row.owner)
  }
  return rows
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
