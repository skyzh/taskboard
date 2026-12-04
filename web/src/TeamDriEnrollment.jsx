import React, { useEffect, useRef, useState } from 'react'
import { queryPath, request, useResource } from './data.js'
import { ReportTime } from './ReportTime.jsx'
import { ResourceStatus } from './shared.jsx'

const enrollmentPath = '/external-agents'
const actions = ['context', 'my-next', 'my-queue', 'task', 'advance-task', 'worker-handoff']

export default function TeamDriEnrollment({ project, board, revision, onChanged }) {
  if (!project?.prefix) return null
  return <EnrollmentForm key={project.prefix}
    project={project} board={board} revision={revision} onChanged={onChanged} />
}

function EnrollmentForm({ project, board, revision, onChanged }) {
  const enrollments = useResource(queryPath(enrollmentPath, { project: project.prefix }), revision)
  const [attach, setAttach] = useState(false)
  const [identity, setIdentity] = useState('')
  const [confirmPrivate, setConfirmPrivate] = useState(false)
  const [credential, setCredential] = useState(null)
  const [confirmRevoke, setConfirmRevoke] = useState(null)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState(null)
  const identityInput = useRef(null)
  const claimInput = useRef(null)
  const privateProject = project.visibility === 'ring1'
  const denied = [401, 403].includes(enrollments.lastError?.status)
  const unavailable = !enrollments.data || Boolean(enrollments.error || enrollments.retryError)
  const locked = busy || Boolean(credential) || unavailable

  useEffect(() => {
    if (credential) claimInput.current?.focus()
  }, [credential])

  function refreshEnrollments() {
    enrollments.retry()
    onChanged?.()
  }

  async function enroll(event) {
    event.preventDefault()
    const value = identity.trim()
    if (locked || confirmRevoke || !value || (privateProject && !confirmPrivate)) return
    setBusy(true)
    setFeedback(null)
    try {
      const result = await request(enrollmentPath, { body: {
        project: project.prefix, actions,
        ...(attach ? { principal: value } : { name: value }),
        ...(privateProject ? { ring1: true } : {}),
      } })
      setIdentity('')
      setConfirmPrivate(false)
      setCredential(result)
      refreshEnrollments()
    } catch (error) {
      setFeedback({ error: true, text: error.message })
    } finally {
      setBusy(false)
    }
  }

  async function changeCredential(id, revoke = false) {
    if (locked) return
    setBusy(true)
    setFeedback(null)
    const path = `${enrollmentPath}/${encodeURIComponent(id)}`
    try {
      if (revoke) {
        await request(path, { method: 'DELETE' })
        setConfirmRevoke(null)
        setFeedback({ text: 'Taskboard credential revoked.' })
        identityInput.current?.focus()
      } else {
        setCredential(await request(`${path}/claim`, { method: 'POST' }))
      }
      refreshEnrollments()
    } catch (error) {
      setFeedback({ error: true, text: error.message })
    } finally {
      setBusy(false)
    }
  }

  function hideCredential() {
    setCredential(null)
    identityInput.current?.focus()
  }

  return (
    <div data-reload-blocked={Boolean(busy || credential || identity || confirmRevoke)}>
      <p>Issue a one-time enrollment credential for {project.title || project.prefix}.</p>
      <ResourceStatus resource={enrollments} label="Team DRI enrollments" />
      {enrollments.data && <>
        <form className="ownership-form integration-registration-form" onSubmit={enroll}>
          <label>
            Team DRI identity
            <select value={attach ? 'existing' : 'new'} disabled={locked} onChange={event => {
              setAttach(event.currentTarget.value === 'existing')
              setIdentity('')
              setFeedback(null)
            }}>
              <option value="new">Create a new Team DRI</option>
              <option value="existing">Use an existing Raft DRI</option>
            </select>
          </label>
          <label>
            {attach ? 'Existing Raft DRI ID' : 'Team DRI name'}
            <input ref={identityInput} value={identity} maxLength={attach ? 160 : 100}
              required readOnly={locked} autoComplete="off" spellCheck={false}
              onChange={event => setIdentity(event.currentTarget.value)} />
          </label>
          {attach && <p>Use the exact ID from the DRI’s signed Taskboard context.</p>}
          {privateProject && <label className="settings-preference settings-welcome-banner">
            <input type="checkbox" checked={confirmPrivate} disabled={locked}
              onChange={event => setConfirmPrivate(event.currentTarget.checked)} />
            Grant access to this private Ring 1 project
          </label>}
          <button type="submit" disabled={locked || Boolean(confirmRevoke) || !identity.trim() || (privateProject && !confirmPrivate)}>
            Issue enrollment credential
          </button>
        </form>
        {credential && !denied && (
          <div className="profile-form personal-codex-token">
            <label>One-time enrollment credential
              <input ref={claimInput} value={credential.claim} onFocus={event => event.currentTarget.select()}
                readOnly autoComplete="off" spellCheck={false} />
            </label>
            <p>Shown only here. Give it directly to the agent before it expires <ReportTime at={credential.expires_at} />.</p>
            <p className="cli-login-command"><code>tasks --url {board} --team-dri {credential.id} login --claim-stdin</code></p>
            <p>Run the command and pass the credential through standard input.</p>
            <button type="button" onClick={hideCredential}>Hide credential</button>
          </div>
        )}
        {feedback && <p role={feedback.error ? 'alert' : 'status'}>{feedback.text}</p>}
        <h4>Existing Team DRI enrollments</h4>
        {enrollments.data.items.length === 0 ? <p>No Team DRI enrollments in this project.</p> : (
          <ul className="personal-codex-connections" role="list">
            {enrollments.data.items.map(({ id, name }) => (
              <li key={id}>
                <div className="integration-dri-id"><strong>{name}</strong><br />Enrollment ID <code>{id}</code></div>
                {confirmRevoke === id ? <>
                  <p>Revoke this DRI’s Taskboard credential? Ticket assignments and any existing Raft sign-in stay available.</p>
                  <button type="button" disabled={locked} onClick={() => changeCredential(id, true)}>Confirm revocation</button>
                  <button type="button" disabled={busy} onClick={() => setConfirmRevoke(null)}>Cancel</button>
                </> : <div className="integration-instruction-actions">
                  <button type="button" disabled={locked || Boolean(confirmRevoke)}
                    aria-label={`Issue new enrollment credential for ${name}`}
                    onClick={() => changeCredential(id)}>Issue new credential</button>
                  <button type="button" disabled={locked || Boolean(confirmRevoke)}
                    aria-label={`Revoke Taskboard credential for ${name}`}
                    onClick={() => setConfirmRevoke(id)}>Revoke credential</button>
                </div>}
              </li>
            ))}
          </ul>
        )}
      </>}
    </div>
  )
}
