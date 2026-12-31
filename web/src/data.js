import { useCallback, useEffect, useRef, useState } from 'react'
import { isBackendError } from './boardAvailability.js'
import { useTrackPageRefresh } from './readFeedback.js'

let activeMutations = 0
let previewRequest
const boardReads = new EventTarget()
const advisoryReasonFields = new Map([
  ['force', 'force_reason'],
  ['force_text', 'force_text_reason'],
  ['confirm_long_park', 'confirm_long_park_reason'],
  ['force_delivery', 'force_delivery_reason'],
  ['force_without_assessment', 'force_without_assessment_reason'],
])

export function configurePreviewData(readRequest) {
  previewRequest = readRequest
}

export function queryPath(path, filters = {}) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    for (const item of Array.isArray(value) ? value : [value]) {
      if (item !== undefined && item !== null && item !== '') params.append(key, item)
    }
  }
  return params.size ? `${path}?${params}` : path
}

export async function request(path, { signal, cache, body, method = body ? 'POST' : 'GET', localErrorCode } = {}) {
  if (previewRequest) return previewRequest(path, method)
  const multipart = body instanceof FormData
  const mutation = method.toUpperCase() !== 'GET'
  if (mutation) activeMutations += 1
  try {
    const response = await fetch('./api/v1' + path, {
      signal,
      cache,
      method,
      credentials: 'same-origin',
      ...(body && (multipart ? { body } : {
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })),
    })
    const data = response.status === 204 ? null : await response.json().catch(() => null)
    if (!response.ok) {
      const message = data?.message || data?.error
      const fallback = isBackendError(response) ? 'Taskboard could not complete this request.' : `Request failed (${response.status}).`
      const error = new Error(typeof message === 'string' ? message : fallback)
      error.status = response.status
      if (typeof data?.code === 'string') error.code = data.code
      const feedback = Array.isArray(data?.feedback) && data.feedback.find(item =>
        item?.level === 'advisory' && advisoryReasonFields.has(item.override)
        && advisoryReasonFields.get(item.override) === item.reason_field)
      if (feedback) error.reasonedOverride = { flag: feedback.override, reason: feedback.reason_field }
      if (error.code === 'ask_recipient_limit') error.askPolicy = data.ask_policy
      if (error.code === 'PARK_ADVISORY_CONFIRMATION_REQUIRED' && Number.isFinite(Date.parse(data.suggested_latest_at))) {
        error.suggestedLatestAt = data.suggested_latest_at
      }
      if (error.code === 'PARK_LIMIT_EXCEEDED' && Number.isFinite(Date.parse(data.latest_park_at))
          && Number.isSafeInteger(data.max_park_hours) && data.max_park_hours > 0) {
        error.parkLimit = { latestAt: data.latest_park_at, hours: data.max_park_hours }
      }
      if (response.status === 409 && error.code === 'WAIT_DEPENDENCY_CYCLE') {
        error.waitCycle = { path: data.path, escalation: data.escalation }
      }
      if (error.code === 'TEXT_LENGTH_CONFIRMATION_REQUIRED' && Number.isSafeInteger(data.limit) && data.limit > 0) {
        error.limit = data.limit
      }
      if (!mutation && isBackendError(error) && (!localErrorCode || error.code !== localErrorCode)
        && path.split('?')[0] !== '/revision' && path !== '/frontend-build') {
        boardReads.dispatchEvent(new Event('backend-error'))
      }
      throw error
    }
    if (response.status !== 204 && data === null) throw new Error('The server returned an invalid response.')
    return data
  } finally {
    if (mutation) activeMutations -= 1
  }
}

export async function signOut() {
  if (previewRequest) return previewRequest('/auth/logout', 'POST')
  activeMutations += 1
  try {
    const response = await fetch('./auth/logout', { method: 'POST', credentials: 'same-origin' })
    if (response.status !== 204) throw new Error('Sign out failed.')
  } finally {
    activeMutations -= 1
  }
}

export function reloadFrontend() {
  if (activeMutations || document.querySelector('[data-reload-blocked="true"]')) return false
  window.location.reload()
  return true
}

function boardForeground() {
  return document.visibilityState === 'visible' && document.hasFocus()
}

export function watchFrontendBuild(onUpdateAvailable, { interval = 5_000 } = {}) {
  const loaded = document.querySelector('meta[name="tasks-frontend-build"]')?.content
  if (!loaded) return
  let active
  let timer
  let foreground = false
  let lastPoll = -Infinity

  async function poll() {
    if (!boardForeground() || active) return
    const controller = new AbortController()
    active = controller
    lastPoll = Date.now()
    try {
      const { build } = await request('/frontend-build', { signal: controller.signal, cache: 'no-store' })
      if (controller.signal.aborted || !boardForeground()) return
      if (typeof build !== 'string' || !/^[a-f0-9]{64}$/.test(build)) return
      onUpdateAvailable(build !== loaded)
    } catch {
      // A disconnected board can check again without interrupting the current page.
    } finally {
      if (active === controller) active = null
    }
  }

  function foregroundChanged() {
    const next = boardForeground()
    if (next === foreground) return
    foreground = next
    if (foreground) {
      if (Date.now() - lastPoll >= interval) poll()
      timer = window.setInterval(poll, interval)
    } else {
      window.clearInterval(timer)
      active?.abort()
      active = null
    }
  }

  document.addEventListener('visibilitychange', foregroundChanged)
  window.addEventListener('focus', foregroundChanged)
  window.addEventListener('blur', foregroundChanged)
  foregroundChanged()
  return () => {
    window.clearInterval(timer)
    document.removeEventListener('visibilitychange', foregroundChanged)
    window.removeEventListener('focus', foregroundChanged)
    window.removeEventListener('blur', foregroundChanged)
    active?.abort()
  }
}

export const BOARD_SYNC_STALE_MS = 120_000

export function revisionInterval(reportTab, fastRefresh) {
  if (fastRefresh) return 5_000
  return ['summary', 'team-overview', 'home'].includes(reportTab) ? 10_000 : 60_000
}

export function watchBoardRevision(onChange, onStatus, { websocket = false, interval = 5_000, sessionRevision } = {}) {
  let previous
  let confirmedAt = -Infinity
  let unavailable = false
  let backendUnavailable = false
  let timer
  let active
  let stream
  let foreground = false
  let lastPoll = -Infinity

  function observed(revision, source, refresh = false, viewerRevision) {
    if (typeof revision !== 'string') throw new Error('The server did not return a revision.')
    if (source === 'socket' && backendUnavailable) return
    if (previous !== revision || unavailable || refresh) {
      const confirmed = previous === undefined && !unavailable && !refresh &&
        Boolean(sessionRevision) && sessionRevision === viewerRevision
      onChange(confirmed)
    }
    if (backendUnavailable || refresh) boardReads.dispatchEvent(new Event('recover'))
    previous = revision
    unavailable = false
    backendUnavailable = false
    const now = new Date()
    confirmedAt = now.getTime()
    onStatus?.({ stale: false, backendUnavailable, checking: false, checkedAt: now.toISOString(), source })
  }

  async function poll({ probe = false, refresh = false } = {}) {
    if (!boardForeground() || active) return
    if (stream?.readyState === 1 && !probe && !backendUnavailable) return
    const controller = new AbortController()
    active = controller
    lastPoll = Date.now()
    onStatus?.({ checking: true })
    try {
      const path = previous === undefined && sessionRevision ? '/revision?viewer=true' : '/revision'
      const { revision, viewer_revision } = await request(path, { signal: controller.signal })
      if (controller.signal.aborted) return
      observed(revision, 'poll', refresh, viewer_revision)
    } catch (error) {
      if (!controller.signal.aborted) {
        unavailable = true
        backendUnavailable = isBackendError(error)
        onStatus?.({ stale: true, backendUnavailable, checking: false })
      }
    } finally {
      if (active === controller) active = null
    }
  }

  function check() {
    if (!boardForeground()) return
    if (websocket && !stream && typeof window.WebSocket === 'function') {
      const url = new URL('./api/v1/revisions', document.baseURI)
      url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
      let next
      try {
        next = new window.WebSocket(url)
      } catch {
        return poll()
      }
      stream = next
      next.onopen = () => {
        if (stream === next && !backendUnavailable) {
          active?.abort()
          active = null
        }
      }
      next.onmessage = event => {
        if (stream !== next) return
        try {
          observed(JSON.parse(event.data).revision, 'socket')
        } catch {
          next.close()
        }
      }
      next.onclose = () => {
        if (stream === next) stream = null
      }
    }
    // A quiet stream has no revision messages to confirm freshness. Check the
    // same signed revision before the last confirmation can age out.
    return poll({ probe: Date.now() - confirmedAt >= BOARD_SYNC_STALE_MS / 2 })
  }

  function stop() {
    window.clearInterval(timer)
    active?.abort()
    active = null
    const previousStream = stream
    stream = null
    previousStream?.close()
  }

  function foregroundChanged() {
    const next = boardForeground()
    if (next === foreground) return
    foreground = next
    if (foreground) {
      if (websocket || Date.now() - lastPoll >= interval) check()
      timer = window.setInterval(check, interval)
    } else {
      stop()
      onStatus?.({ checking: false })
    }
  }

  const probeBackend = () => {
    if (interval === 5_000 || Date.now() - lastPoll >= interval) return poll({ probe: true })
  }
  boardReads.addEventListener('backend-error', probeBackend)
  document.addEventListener('visibilitychange', foregroundChanged)
  window.addEventListener('focus', foregroundChanged)
  window.addEventListener('blur', foregroundChanged)
  foregroundChanged()
  return {
    // Navigating between Team and Activity changes the polling cadence.
    // Check immediately, keeping the last revision for comparison on Back.
    setInterval(next) {
      if (next === interval) return
      interval = next
      if (!foreground) return
      window.clearInterval(timer)
      active?.abort()
      active = null
      check()
      timer = window.setInterval(check, interval)
    },
    retry: () => poll({ probe: true, refresh: true }),
    stop() {
      boardReads.removeEventListener('backend-error', probeBackend)
      document.removeEventListener('visibilitychange', foregroundChanged)
      window.removeEventListener('focus', foregroundChanged)
      window.removeEventListener('blur', foregroundChanged)
      stop()
    },
  }
}

export function useResource(path, revision = 0, { localErrorCode, trackRefresh = true, retryOnRecovery = true, trace, reader = request } = {}) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState(null)
  const retry = useCallback(() => setAttempt(value => value + 1), [])

  // A slow read can span several polls. Only a change of scope or an explicit
  // retry should cancel it. Keep just the newest revision for the next read.
  const refresh = useRef(null)
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    let busy = false
    let latest
    async function load(revision) {
      latest = revision
      if (busy) return
      busy = true
      const read = trace?.(revision)
      let outcome
      try {
        const data = await reader(path, { signal: controller.signal, localErrorCode })
        read?.('receive', data)
        outcome = { data }
      } catch (error) {
        outcome = { error }
      }
      if (controller.signal.aborted) {
        read?.(outcome.error ? 'abort' : 'stale')
        return
      }
      read?.(outcome.error ? 'error' : 'apply')
      setResult(previous => ({
        path, revision, attempt,
        ...(isBackendError(outcome.error) && previous?.path === path && { data: previous.data }),
        ...outcome,
      }))
      busy = false
      if (latest !== revision) load(latest)
    }
    refresh.current = load
    return () => {
      refresh.current = null
      controller.abort()
    }
  }, [path, attempt, localErrorCode, trace, reader])

  useEffect(() => {
    refresh.current?.(revision)
  }, [path, revision, attempt, localErrorCode, trace, reader])

  const samePath = result != null && result.path === path
  const current = samePath && result.revision === revision && result.attempt === attempt
  const lastError = samePath ? result.error : undefined
  const pending = Boolean(path && !current)
  const data = samePath ? result.data : undefined
  const retryError = pending && samePath && result.attempt !== attempt ? lastError : undefined
  useTrackPageRefresh(trackRefresh && pending, data !== undefined || retryError)
  useEffect(() => {
    if (!retryOnRecovery || !current || !isBackendError(lastError)) return
    boardReads.addEventListener('recover', retry)
    return () => boardReads.removeEventListener('recover', retry)
  }, [current, lastError, retry, retryOnRecovery])

  return {
    data,
    error: current ? result.error : undefined,
    lastError,
    retryError,
    pending,
    retry,
  }
}

const identity = value => value

export function useLoadedPages(path, filters, revision, {
  limit = 20, moreLimit = limit, cursorParam = 'before', readPage = identity, firstPage, enabled = true,
  rememberedNavigation, navigationKey, keepErrorWhilePending = false, loadAll = false, cacheScope, trace,
} = {}) {
  const base = path ? queryPath(path, { ...filters, limit }) : null
  const continuation = path ? queryPath(path, { ...filters, limit: moreLimit }) : null
  const memoryKey = navigationKey ? JSON.stringify([navigationKey, base]) : base
  const [navigation, setNavigation] = useState(() => rememberedNavigation?.current[memoryKey] || { base, count: 1 })
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState(null)
  const cached = useRef(null)
  const count = navigation.base === base ? navigation.count : rememberedNavigation?.current[memoryKey]?.count ?? 1
  const key = JSON.stringify([base, cacheScope, count, revision, attempt, loadAll])

  useEffect(() => {
    if (!base || !enabled) return
    const controller = new AbortController()
    const previous = cached.current
    const sameList = previous?.base === base && previous.cacheScope === cacheScope
    // A revision can restart an unfinished continuation from page one.
    const requestingMore = sameList && count > previous.count
    const reusable = sameList && previous.revision === revision && previous.firstPage === firstPage
      && (previous.attempt === attempt || requestingMore)
    let loaded = reusable ? previous.loaded : 0
    let data = reusable ? previous.data : undefined
    let restarted = false
    async function load() {
      let read
      try {
        while ((loadAll || loaded < count) && (loaded === 0 || data.next_cursor != null)) {
          const cursor = data?.next_cursor
          const url = cursor == null ? base : continuation + '&' + new URLSearchParams({ [cursorParam]: cursor })
          const supplied = loaded === 0 && firstPage
          read = supplied ? undefined : trace?.(revision, loaded)
          const page = supplied || readPage(await request(url, { signal: controller.signal }))
          read?.('receive', page)
          if (controller.signal.aborted) {
            read?.('stale')
            return
          }
          // An All reports continuation can succeed with fewer visible projects.
          // Clear even the error fallback before waiting for replacement rows.
          const prior = data ?? (sameList ? cached.current?.data : null)
          if (path === '/reports' && prior && prior.visibility_id !== page.visibility_id) {
            cached.current = null
            setResult(null)
            if (cursor != null) {
              if (restarted) throw new Error('Project access changed again. Retry to reload reports.')
              restarted = true
              loaded = 0
              data = undefined
              continue
            }
          }
          const items = [...(data?.items || []), ...page.items]
          // Changes in priority, execution, or active work can move rows past a cursor.
          const rowKey = path === '/reports' ? 'owner' : path === '/notifications/inbox' ? 'key' : 'id'
          data = { ...data, ...page, items: cursor != null && (loadAll || ['/tasks', '/reports/workers', '/reports'].includes(path))
            ? [...new Map(items.map(item => [item[rowKey], item])).values()]
            : items }
          // A continuation may omit its optional count. It only describes its own cursor.
          if (!Object.hasOwn(page, 'remaining_count')) delete data.remaining_count
          read?.('apply')
          loaded += 1
        }
        if (controller.signal.aborted) return
        const finalPage = data?.next_cursor == null
        const appended = requestingMore && (loaded > previous.loaded || finalPage)
        const finished = finalPage && (appended || (sameList && previous.finished))
        const snapshot = { base, cacheScope, revision, firstPage, attempt, count, loaded, data, finished }
        if (loadAll && rememberedNavigation) rememberedNavigation.current[memoryKey] = { base, count: loaded }
        cached.current = snapshot
        setResult({ key, firstPage, snapshot, appended })
      } catch (error) {
        read?.(controller.signal.aborted ? 'abort' : 'error')
        if (controller.signal.aborted) return
        // Restricted projects return 404 to callers who cannot see them.
        const unavailable = [401, 403, 404].includes(error.status)
        if (unavailable) cached.current = null
        setResult({ key, base, cacheScope, firstPage, snapshot: cached.current, error, attempt })
      }
    }

    load()
    return () => controller.abort()
  }, [base, cacheScope, continuation, count, cursorParam, enabled, firstPage, key, loadAll, memoryKey, path, readPage, rememberedNavigation, revision, trace])

  const pending = Boolean(base && (!enabled || result?.key !== key || result.firstPage !== firstPage))
  const snapshot = result?.snapshot?.base === base && result.snapshot.cacheScope === cacheScope ? result.snapshot : null
  const error = pending && (!keepErrorWhilePending || result?.base !== base || result.cacheScope !== cacheScope)
    ? null : result?.error
  const moreError = error && snapshot?.data.next_cursor != null && count > snapshot.count ? error : null
  const loadingMore = pending && Boolean(snapshot && count > snapshot.count)
  const retryError = pending && result?.base === base && result.cacheScope === cacheScope
    && result.attempt !== attempt ? result.error : undefined
  useTrackPageRefresh(pending && enabled && (!firstPage || count > 1 || loadAll),
    snapshot || firstPage || retryError)
  return {
    data: snapshot?.data ?? firstPage,
    pending,
    loadingMore,
    appended: Boolean(snapshot && !pending && result?.appended),
    finished: Boolean(snapshot?.finished),
    moreLimit,
    error: moreError ? null : error,
    retryError: loadingMore ? undefined : retryError,
    moreError,
    retryMoreError: loadingMore ? retryError : undefined,
    retry: () => setAttempt(number => number + 1),
    loadMore: !loadAll && !pending && !error && snapshot?.data.next_cursor != null
      ? () => {
          const next = { base, count: count + 1 }
          if (rememberedNavigation) rememberedNavigation.current[memoryKey] = next
          setNavigation(next)
        }
      : null,
  }
}
