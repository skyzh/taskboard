import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { request, useResource } from './data.js'
import { RetainedReadStatus, Timestamp, profileName } from './shared.jsx'

const storageUnavailable = 'attachment_storage_unavailable'
const attachmentsDisabled = 'attachments_disabled'
const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 })

function size(bytes) {
  if (bytes >= 1024 ** 2) return `${number.format(bytes / 1024 ** 2)} MiB`
  if (bytes >= 1024) return `${number.format(bytes / 1024)} KiB`
  return `${number.format(bytes)} B`
}

export default function TicketAttachments({ ticket, revision, readOnly, onChanged }) {
  const path = `/tasks/${encodeURIComponent(ticket)}/attachments`
  const list = useResource(path, revision, { localErrorCode: storageUnavailable })
  const input = useRef(null)
  const heading = useRef(null)
  const retryFocus = useRef(null)
  const [selection, setSelection] = useState(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [confirming, setConfirming] = useState(null)
  const loadError = list.error ?? list.retryError
  const data = list.data
  const canEdit = !readOnly && data?.can_edit
  const editable = canEdit && !list.pending && !list.lastError
  const tooLarge = selection && selection.file.size > data?.max_upload_bytes
  useEffect(() => {
    if (readOnly) {
      setSelection(null)
      setConfirming(null)
    }
  }, [readOnly])

  useLayoutEffect(() => {
    if (list.pending || !retryFocus.current) return
    if (!retryFocus.current.isConnected && document.activeElement === document.body) {
      heading.current?.focus({ preventScroll: true })
    }
    retryFocus.current = null
  }, [list.pending])

  function retry() {
    retryFocus.current = document.activeElement
    list.retry()
  }

  function select(file) {
    setSelection(file ? { file, id: crypto.randomUUID() } : null)
    setError('')
  }

  async function save(action, clear) {
    setPending(true)
    setError('')
    try {
      await action()
      clear()
      list.retry()
      onChanged?.()
    } catch (failure) {
      if ([401, 403, 404].includes(failure.status) || failure.code === attachmentsDisabled) list.retry()
      if (failure.code === 'upload_id_conflict') {
        clear()
        setError('This upload ID is already in use. Select the file again to start a new upload.')
      } else {
        setError(failure.message)
      }
    } finally {
      setPending(false)
    }
  }

  function upload(event) {
    event.preventDefault()
    if (!editable || pending || !selection || tooLarge) return
    const body = new FormData()
    body.set('file', selection.file)
    body.set('upload_id', selection.id)
    save(() => request(path, { body }), () => {
      select(null)
      if (input.current) input.current.value = ''
    })
  }

  if (list.lastError?.code === attachmentsDisabled) return null

  return (
    <section className="ticket-attachments" aria-label="Attachments" data-reload-blocked={pending || (canEdit && Boolean(selection))}>
      <div className="ticket-attachments-heading">
        <h2 ref={heading} tabIndex={-1}>Attachments</h2>
        {data && <RetainedReadStatus message="Couldn’t refresh attachments." failed={Boolean(list.lastError)}
          pending={list.pending} retry={retry} retryLabel="Retry loading attachments" />}
      </div>
      {list.pending && !data && !loadError && <p role="status">Loading attachments…</p>}
      {!data && loadError && (
        <div className="section-message" role="status">
          <p>{loadError.code === storageUnavailable ? 'Attachment storage is unavailable.' : loadError.message}</p>
          <button type="button" aria-disabled={list.pending || undefined}
            onClick={list.pending ? undefined : retry}>Retry loading attachments</button>
        </div>
      )}
      {data && <>
        {!data.attachments.length && <p>No attachments yet.</p>}
        {data.attachments.length > 0 && <ul className="attachment-list" role="list">
          {data.attachments.map(attachment => (
            <li key={attachment.id}>
              <a href={attachment.download_url} download={attachment.filename} aria-label={`Download ${attachment.filename}`}>{attachment.filename}</a>
              <span className="event-meta">{size(attachment.size_bytes)} · {profileName(attachment.created_by)} · <Timestamp at={attachment.created_at} /></span>
              {canEdit && (confirming === attachment.id ? <div className="attachment-actions">
                <button type="button" disabled={pending || !editable} onClick={() =>
                  save(() => request(`${path}/${encodeURIComponent(attachment.id)}`, { method: 'DELETE' }), () => setConfirming(null))
                }>Confirm removal</button>
                <button type="button" disabled={pending} onClick={() => setConfirming(null)}>Keep file</button>
              </div> : <button type="button" disabled={pending || !editable} aria-label={`Remove ${attachment.filename}`}
                onClick={() => { setConfirming(attachment.id); setError('') }}>Remove</button>)}
            </li>
          ))}
        </ul>}
        {canEdit && <form className="attachment-actions" onSubmit={upload}>
          <label>Choose an attachment
            <input type="file" ref={input} disabled={!editable || pending}
              onChange={event => select(event.target.files?.[0])} />
          </label>
          <button type="submit" disabled={!editable || pending || !selection || tooLarge}>Upload attachment</button>
          {selection && <span className="event-meta">{selection.file.name}</span>}
          <span className="event-meta">Maximum file size {size(data.max_upload_bytes)}</span>
        </form>}
      </>}
      {canEdit && tooLarge && <p role="alert">Choose a file within the upload limit.</p>}
      {error && <p role="alert">{error}</p>}
    </section>
  )
}
