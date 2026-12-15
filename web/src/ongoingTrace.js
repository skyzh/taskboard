// Only the signed session can opt in. The server owns the development
// allowlist. Never take a destination, label or request URL from the caller.
export function createOngoingTrace(config) {
  if (!config || typeof window === 'undefined') return
  const { build, origin, expires_at: expiry } = config
  const until = Math.min(Date.parse(expiry), Date.now() + 15 * 60_000)
  if (window.location.protocol !== 'https:' || origin !== window.location.origin ||
      typeof build !== 'string' || !/^[a-f0-9]{40}$/.test(build) ||
      typeof expiry !== 'string' || !/T.*(?:Z|\+00:00)$/.test(expiry) || !(until > Date.now())) return

  let page
  try {
    page = crypto.randomUUID().replaceAll('-', '')
  } catch {
    return
  }
  const start = performance.now()
  const aliases = new Map()
  const pending = []
  let visible = []
  let filterBits = 0
  let seq = 0
  let request = 0
  let timer
  let stopped = false

  function stop() {
    stopped = true
    clearTimeout(timer)
    pending.length = 0
    aliases.clear()
  }

  // Only page-local integer aliases leave the browser. Match a response
  // to its rendered rows even when a task has become a history event.
  function alias(source, id) {
    const key = source + ':' + id
    if (!aliases.has(key)) aliases.set(key, aliases.size + 1)
    return aliases.get(key)
  }

  async function send() {
    timer = undefined
    if (stopped || Date.now() >= until) return stop()
    // All wire fields are ASCII. Keep each batch below 16 KiB.
    const events = pending.splice(0, 32)
    const serialize = () => JSON.stringify({ page, build, events })
    while (events.length && serialize().length > 16384) pending.unshift(events.pop())
    if (!events.length) return stop()
    if (pending.length) timer = setTimeout(send, 250)
    try {
      // No mutation accounting, page path, redirects, retry or UI feedback.
      const response = await fetch('./api/v1/reports/ongoing-trace', {
        method: 'POST', mode: 'same-origin', credentials: 'same-origin', redirect: 'error',
        referrerPolicy: 'origin', headers: { 'Content-Type': 'application/json' }, body: serialize(),
      })
      if (response.status !== 204) stop()
    } catch {
      stop()
    }
  }

  function record(source, phase, generation, id, index, rows) {
    if (stopped) return
    if (Date.now() >= until || seq >= 512 || pending.length >= 64) return stop()
    pending.push({ seq: ++seq, ms: Math.floor(performance.now() - start), generation, request: id,
      source, phase, page_index: index, filter_bits: filterBits, ...rows })
    timer ??= setTimeout(send, 250)
  }

  function reader(source) {
    return (generation, index = 0) => {
      if (stopped) return
      const id = ++request
      record(source, 'start', generation, id, index)
      return (phase, data) => {
        if (stopped) return
        const items = source === 'schedules' && data
          ? [data.recurring, data.project_maintenance, data.maintenance?.schedule].flat().filter(Boolean)
          : data?.items
        const ids = Array.isArray(items) && items.slice(0, 256).flatMap(item =>
          source === 'goals' && Array.isArray(item?.schedules) && item.schedules.length
            ? item.schedules.map(schedule => alias(source, item.goal_id + ':' + schedule.action))
            : alias(source, item?.goal_id ?? item?.id))
        record(source, phase, generation, id, index, ids ? { visible: ids.slice(0, 256) } : undefined)
      }
    }
  }

  const sources = { task: 'tasks', history: 'outcomes', goal: 'goals', schedule: 'schedules' }
  function commit(generation, filters, rows, refit = false) {
    if (stopped) return
    filterBits = Number(filters.history) | (Number(filters.stale) << 1) | (Number(filters.owners.length > 0) << 2)
    const next = rows.map(({ kind, item, schedule }) => alias(sources[kind],
      kind === 'goal' && schedule ? item.goal_id + ':' + schedule.action : item.goal_id ?? item.id))
    // Resizing can hide or reveal history without a React commit. Avoid spending
    // the capture budget on resize events that leave the visible list unchanged.
    if (refit && next.length === visible.length && next.every((id, i) => id === visible[i])) return
    const before = new Set(visible)
    const after = new Set(next)
    record('view', 'commit', generation, 0, 0, {
      added: next.filter(id => !before.has(id)).slice(0, 256),
      removed: visible.filter(id => !after.has(id)).slice(0, 256),
      visible: next.slice(0, 256),
    })
    visible = next
  }

  // Keep per-source aliases for the four sections of the same response.
  function report(generation) {
    const reads = Object.values(sources).map(source => [source, reader(source)(generation)])
    return (phase, data) => {
      for (const [source, read] of reads) read?.(phase, data?.[source])
    }
  }
  return { report, commit, stop }
}
