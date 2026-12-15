import React, { useEffect, useId, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { request, useResource } from './data.js'
import SegmentedControl from './SegmentedControl.jsx'
import { ResourceStatus } from './shared.jsx'
import { ProjectIcon } from './ProjectPicker.jsx'
import './projectSettings.css'

const permissionPath = '/admin/project-creation'

function ProjectCreation({ revision, onProjectCreated }) {
  const permissions = useResource(permissionPath, revision)
  const [busy, setBusy] = useState(false)
  const [projectResult, setProjectResult] = useState(null)
  const canCreate = permissions.data?.can_create_project === true
  const disabled = busy || permissions.pending

  async function createProject(event) {
    event.preventDefault()
    if (disabled) return
    const form = event.currentTarget
    const fields = new FormData(form)
    const prefix = fields.get('prefix').trim().toUpperCase()
    const title = fields.get('title').trim()
    const visibility = fields.get('visibility')
    setBusy(true)
    setProjectResult(null)
    try {
      const { project } = await request('/projects', {
        body: { prefix, title, ...(visibility === 'ring1' && { visibility }) },
      })
      form.reset()
      setProjectResult({ project })
      onProjectCreated()
    } catch (error) {
      setProjectResult({ error: true, message: error.message })
      if (error.status === 403) permissions.retry()
    } finally {
      setBusy(false)
    }
  }

  if ([401, 403, 404].includes(permissions.error?.status)) return null
  if (!permissions.error && !canCreate) return null

  return (
    <>
      <ResourceStatus resource={permissions} label="project permissions" />
      {canCreate && (
        <form className="ownership-form project-create-form" onSubmit={createProject}>
          <h3>Create project</h3>
          <label>Project name <input name="title" required disabled={disabled} /></label>
          <label>
            Project code
            <input name="prefix" required disabled={disabled} autoCapitalize="characters"
              pattern="[A-Za-z][A-Za-z0-9]{0,7}" maxLength={8} aria-describedby="project-code-help" />
          </label>
          <p className="report-note" id="project-code-help">Use one to eight letters or numbers, starting with a letter.
            The code appears in ticket IDs, such as OPS-1.</p>
          <label>
            Visibility
            <select name="visibility" defaultValue="shared" disabled={disabled} aria-describedby="project-visibility-help">
              <option value="shared">Shared</option>
              <option value="ring1">Ring 1 (private)</option>
            </select>
          </label>
          <p className="report-note" id="project-visibility-help">
            Only listed people and agents can open a Ring 1 project and its tickets, knowledge, and activity.
          </p>
          <button type="submit" disabled={disabled}>Create project</button>
        </form>
      )}
      {projectResult?.error && <p role="alert">{projectResult.message}</p>}
      {projectResult?.project && <p role="status">
        <BoardLink href={`#project=${encodeURIComponent(projectResult.project.prefix)}`}>
          Open {projectResult.project.title}
        </BoardLink>
        {projectResult.project.visibility === 'ring1' && <>
          {' · '}
          <BoardLink href={`#settings?section=permissions&project=${encodeURIComponent(projectResult.project.prefix)}`}>
            Manage Ring 1 access
          </BoardLink>
        </>}
      </p>}
    </>
  )
}

const projectViews = [
  { value: 'active', label: 'Active' },
  { value: 'archived', label: 'Archived' },
]

function ProjectLifecycleDialog({ project, onClose, onChanged }) {
  const dialog = useRef(null)
  const title = useId()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const archived = Boolean(project.archived_at)
  const action = archived ? 'Restore' : 'Archive'
  const endpoint = `/projects/${encodeURIComponent(project.prefix)}/${action.toLowerCase()}`
  const preview = useResource(archived ? null : endpoint)
  const blockers = preview.data?.blockers
  const canConfirm = !busy && (archived || (!preview.pending && !preview.error && blockers?.length === 0))

  useEffect(() => {
    dialog.current?.showModal()
  }, [])

  async function confirm(event) {
    event.preventDefault()
    if (!canConfirm) return
    setBusy(true)
    setError(null)
    try {
      const result = await request(endpoint, { body: {} })
      onChanged(result.project)
    } catch (failure) {
      setError(failure.message)
      if (!archived && failure.status === 409) preview.retry()
    } finally {
      setBusy(false)
    }
  }

  return (
    <dialog ref={dialog} className="project-lifecycle-dialog" aria-labelledby={title}
      onClose={onClose} onCancel={event => { if (busy) event.preventDefault() }}>
      <form onSubmit={confirm}>
        <h3 id={title}>{action} {project.title}?</h3>
        <p>{archived ? 'The project will appear in active views. Paused schedules stay paused.'
          : 'The project will leave active views. Its history and existing links will stay available.'}</p>
        <ResourceStatus resource={preview} label="archive blockers" />
        {blockers?.length > 0 && <>
          <p>Resolve these items before archiving.</p>
          <ul>
            {blockers.map(({ kind, message, count, href }) => {
              const label = count > 0 ? `${message} (${count})` : message
              return <li key={kind}>{href
                ? <BoardLink href={href.replace(/^\//, './')} onClick={onClose}>{label}</BoardLink> : label}</li>
            })}
          </ul>
        </>}
        {error && <p role="alert">{error}</p>}
        <div className="project-lifecycle-actions">
          <button type="button" disabled={busy} onClick={() => dialog.current.close()}>Cancel</button>
          <button type="submit" disabled={!canConfirm}>{action}</button>
        </div>
      </form>
    </dialog>
  )
}

function IconUpload({ project, reload }) {
  const [file, setFile] = useState(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)

  async function submit(event) {
    event.preventDefault()
    if (!file || saving) return
    const form = event.currentTarget
    setSaving(true)
    setError('')
    try {
      const body = new FormData()
      body.append('icon', file)
      await request(`/projects/${encodeURIComponent(project.prefix)}/icon`, { body })
      form.reset()
      setFile(null)
      setSaved(true)
      reload()
    } catch (failure) {
      setError(failure.message)
    } finally {
      setSaving(false)
    }
  }

  return <details>
    <summary>{project.icon_url ? 'Replace icon' : 'Add icon'}</summary>
    <form className="ownership-form" onSubmit={submit} data-reload-blocked={saving || Boolean(file)}>
      <label>Icon for {project.title}
        <input type="file" accept="image/png,image/jpeg,image/webp" disabled={saving} required
          onChange={event => {
            const next = event.target.files[0]
            const tooLarge = next?.size > 1024 * 1024
            setSaved(false)
            setError(tooLarge ? 'Choose an image up to 1 MiB.' : '')
            setFile(tooLarge ? null : next)
          }} />
      </label>
      <small>PNG, JPEG or WebP. Up to 1 MiB and 4096 pixels per side.</small>
      <button disabled={saving || !file}>{saving ? 'Uploading…' : 'Save icon'}</button>
      {error && <p role="alert">{error}</p>}
      {saved && <p role="status">Icon saved.</p>}
    </form>
  </details>
}

export default function ProjectSettings({ active, activeProjects = {}, canEdit, revision, onProjectCreated }) {
  const [view, setView] = useState('active')
  const [selected, setSelected] = useState(null)
  const [result, setResult] = useState(null)
  const heading = useRef(null)
  const opener = useRef(null)
  const archived = view === 'archived'
  const archivedProjects = useResource(active && archived ? '/projects?lifecycle=archived' : null, revision)
  const directory = archived ? archivedProjects : activeProjects
  const projects = directory.data?.items

  useEffect(() => {
    if (active && result) heading.current?.focus()
  }, [active, result])

  useEffect(() => {
    if (!active) setSelected(null)
  }, [active])

  function changed(project) {
    setSelected(null)
    setResult(`${project.title} ${project.archived_at ? 'archived' : 'restored'}.`)
    onProjectCreated()
  }

  return (
    <section className="panel settings-panel" aria-labelledby="project-settings">
      <h2 id="project-settings" tabIndex={-1} ref={heading}>Projects</h2>
      <SegmentedControl label="Project status" value={view} options={projectViews}
        onChange={value => { setView(value); setResult(null) }} />
      <ResourceStatus resource={directory} label={archived ? 'archived projects' : 'active projects'} />
      {projects?.length > 0 && (
        <ul className="project-settings-list" aria-label={archived ? 'Archived projects' : 'Active projects'}>
          {projects.map(project => {
            const prefix = encodeURIComponent(project.prefix)
            const action = archived ? 'Restore' : 'Archive'
            return <li key={project.prefix}>
              <div>
                <ProjectIcon project={project} />
                <BoardLink href={archived ? `#activity?project=${prefix}` : `#project=${prefix}`}>{project.title}</BoardLink>
                {' '}<span className="report-note">{project.prefix}</span>
                {canEdit && !archived && project.can_manage_icon &&
                  <IconUpload project={project} reload={activeProjects.retry} />}
                {canEdit && archived && project.can_manage_ring1 && (
                  <BoardLink className="project-settings-access" href={`#settings?section=permissions&project=${prefix}`}>
                    Manage Ring 1 access
                  </BoardLink>
                )}
              </div>
              {canEdit && project.can_manage_lifecycle && <button type="button" aria-disabled={directory.pending || undefined}
                aria-label={`${action} ${project.title}`} onClick={event => {
                  if (directory.pending) return
                  opener.current = event.currentTarget
                  setSelected(project)
                  setResult(null)
                }}>{action}</button>}
            </li>
          })}
        </ul>
      )}
      {projects?.length === 0 && <p className="section-message">{archived ? 'No archived projects.' : 'No active projects.'}</p>}
      {result && <p role="status">{result}</p>}
      {canEdit && !archived && <ProjectCreation revision={revision} onProjectCreated={onProjectCreated} />}
      {canEdit && active && selected && <ProjectLifecycleDialog project={selected} onClose={() => {
        setSelected(null)
        opener.current?.focus()
      }} onChanged={changed} />}
    </section>
  )
}
