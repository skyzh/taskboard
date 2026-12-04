import React, { useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { queryPath, request, useResource } from './data.js'
import { projectHref } from './projectScope.js'
import { ResourceStatus, taskHref } from './shared.jsx'

const driKinds = { team_dri: 'Team DRI', local_dri: 'Local DRI' }
const hiddenStatuses = [401, 403, 404]

function displayName(dri) {
  return [dri.name, driKinds[dri.kind], dri.handle && `@${dri.handle}`].filter(Boolean).join(' · ')
}

function LocalDriCreation({ path, project, revision, onChanged }) {
  const existing = useResource(path, revision)
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null)
  const allowed = Array.isArray(existing.data?.local_dris) && !hiddenStatuses.includes(existing.lastError?.status)

  async function create(event) {
    event.preventDefault()
    const trimmed = name.trim()
    if (!trimmed || busy || !allowed) return
    setResult(null)
    setBusy(true)
    try {
      const { local_dri: dri } = await request(path, { body: { name: trimmed } })
      if (dri?.project !== project || !dri.id) throw new Error('Taskboard did not confirm the Local DRI.')
      setName('')
      setResult({ dri })
      onChanged()
    } catch (error) {
      setResult({ error: error.message })
      if (hiddenStatuses.includes(error.status)) existing.retry()
    } finally {
      setBusy(false)
    }
  }

  if (hiddenStatuses.includes(existing.lastError?.status)) return null
  return <>
    <ResourceStatus resource={existing} label="Local DRI registration" />
    {allowed && <form className="ownership-form" onSubmit={create} data-reload-blocked={Boolean(busy || name)}>
      <h4>Create a Local DRI</h4>
      <label>Name <input value={name} maxLength={80} required disabled={busy}
        onChange={event => setName(event.currentTarget.value)} /></label>
      <button type="submit" disabled={busy || !name.trim()}>{busy ? 'Creating…' : 'Create Local DRI'}</button>
      {result?.error && <p role="alert">{result.error}</p>}
      {result?.dri && <p role="status">
        Created {result.dri.name}.{' '}
        <BoardLink href={projectHref('#integrations?workflow=local-dri', project)}>Set up this Local DRI</BoardLink>
      </p>}
    </form>}
  </>
}

function DriRemoval({ path, project, directory, onChanged }) {
  const [principal, setPrincipal] = useState('')
  const [destination, setDestination] = useState('')
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null)
  const items = directory.data.items
  const selected = items.find(item => item.id === principal)
  const activeRuns = preview?.active_worker_runs ?? []
  const previewBlocked = Boolean(preview?.assignments.some(item => item.blocker) || activeRuns.length)

  async function loadPreview(event) {
    event.preventDefault()
    if (busy || !selected) return
    setBusy(true)
    setPreview(null)
    setDestination('')
    setResult(null)
    try {
      const data = await request(queryPath(path, { principal }))
      if (data.project !== project || data.principal !== principal || !data.preview
          || !Array.isArray(data.assignments) || !Array.isArray(data.destinations)) {
        throw new Error('Taskboard did not confirm the removal preview.')
      }
      setPreview({ ...data, dri: selected })
    } catch (error) {
      setResult({ error: error.message })
      if (hiddenStatuses.includes(error.status)) directory.retry()
    } finally {
      setBusy(false)
    }
  }

  async function remove(event) {
    event.preventDefault()
    if (busy || !preview || !destination || previewBlocked) return
    const next = destination === 'unassigned' ? null : preview.destinations.find(item => item.id === destination)
    if (next === undefined) return
    setBusy(true)
    setResult(null)
    try {
      const data = await request(path, {
        body: { principal, destination: next?.id ?? null, preview: preview.preview },
      })
      if (data.project !== project || data.principal !== principal || data.destination !== (next?.id ?? null)) {
        throw new Error('Taskboard did not confirm the removal. Retry to verify the same request.')
      }
      setPrincipal('')
      setPreview(null)
      setDestination('')
      setResult({ message: `${preview.dri.name} was removed from ${project}.` })
      onChanged()
    } catch (error) {
      if (error.status === 409) setPreview(null)
      if (hiddenStatuses.includes(error.status)) directory.retry()
      setResult({ error: error.message })
    } finally {
      setBusy(false)
    }
  }

  return <section aria-labelledby="project-dri-removal">
    <h4 id="project-dri-removal">Remove a DRI</h4>
    {!items.length && !result && <p>No DRIs are available to remove from this project.</p>}
    {items.length > 0 && <form className="ownership-form" onSubmit={loadPreview}>
      <label>DRI to remove
        <select value={principal} required disabled={busy} onChange={event => {
          setPrincipal(event.currentTarget.value)
          setPreview(null)
          setResult(null)
        }}>
          <option value="">Choose a DRI</option>
          {items.map(item => <option key={item.id} value={item.id}>{displayName(item)}</option>)}
        </select>
      </label>
      <button type="submit" disabled={!selected || busy}>Preview removal</button>
    </form>}
    {preview && <form className="ownership-form project-dri-preview" onSubmit={remove}>
      <h5>Assignments for {preview.dri.name}</h5>
      {preview.assignments.length ? <ul>
        {preview.assignments.map(item => <li key={item.key}>
          <BoardLink href={projectHref(taskHref(item.key), project)}>{item.key} · {item.title}</BoardLink>
          {item.blocker && <p>{item.blocker}</p>}
        </li>)}
      </ul> : <p>This DRI has no assignments to move.</p>}
      {activeRuns.length > 0 && <>
        <h5>Worker runs to finish or stop</h5>
        <ul>{activeRuns.map(item => <li key={item.run}>
          <BoardLink href={projectHref(taskHref(item.key), project)}>{item.key} · {item.title}</BoardLink>
          <p>{item.message}</p>
        </li>)}</ul>
      </>}
      <label>Destination for assignments
        <select value={destination} onChange={event => setDestination(event.currentTarget.value)}
          disabled={busy || previewBlocked} required>
          <option value="">Choose a destination</option>
          <option value="unassigned">Unassigned</option>
          {preview.destinations.map(item => <option key={item.id} value={item.id}>{displayName(item)}</option>)}
        </select>
      </label>
      <div className="project-dri-actions">
        <button type="submit" disabled={busy || !destination || previewBlocked}>
          {busy ? 'Removing…' : `Remove ${preview.dri.name} from ${project}`}
        </button>
        <button type="button" disabled={busy} onClick={() => { setPreview(null); setResult(null) }}>Cancel</button>
      </div>
    </form>}
    {result && <p role={result.error ? 'alert' : 'status'}>{result.error || result.message}</p>}
  </section>
}

export default function ProjectDriSettings({ actor, project, revision, onChanged }) {
  const root = `/projects/${encodeURIComponent(project.prefix)}`
  const path = `${root}/dris/removal`
  const directory = useResource(path, revision)
  const ready = directory.data?.project === project.prefix && Array.isArray(directory.data.items)
  if (hiddenStatuses.includes(directory.lastError?.status)) return null

  return <section className="project-dri-settings" aria-labelledby="project-dri-settings">
    <h3 id="project-dri-settings">Project DRIs</h3>
    <ResourceStatus resource={directory} label="project DRIs" />
    {ready && <>
      <p><BoardLink href={projectHref('#integrations?workflow=raft-dri', project.prefix)}>Set up a Team DRI</BoardLink></p>
      {actor.kind === 'human' && project.visibility !== 'ring1' && <LocalDriCreation path={`${root}/local-dris`}
        project={project.prefix} revision={revision} onChanged={onChanged} />}
      <DriRemoval path={path} project={project.prefix} directory={directory} onChanged={onChanged} />
    </>}
  </section>
}
