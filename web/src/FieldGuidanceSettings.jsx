import IdentitySelect from './IdentitySelect.jsx'
import React, { useEffect, useId, useRef, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { request, useLoadedPages } from './data.js'
import { FieldHelp, fieldGuidancePath, useFieldGuidance, agentPromptLabels as promptLabels } from './FieldGuidance.jsx'
import { LoadMore, ResourceStatus, profileName } from './shared.jsx'
import TicketFieldSettings from './TicketFieldSettings.jsx'

const fieldLabels = { title: 'Title', brief: 'Brief', next_step: 'Next step', activity: 'Activity' }
const sourceLabels = { agent: 'Agent override', project: 'Project override', board: 'Board guidance', default: 'Built-in guidance' }

function GuidanceRow({ project, field, title, entry, reload, editable, prompt = false, agent, agentPicker, children, rowId }) {
  const headingId = useId()
  const helpId = useId()
  const editButton = useRef(null)
  const form = useRef(null)
  const restoreFocus = useRef(false)
  const [draft, setDraft] = useState(null)
  const [saving, setSaving] = useState(false)
  const [result, setResult] = useState(null)
  const editing = editable && draft !== null
  const canSave = editing && !saving && draft.trim() && draft.trim() !== entry.guidance
  const maxLength = prompt ? entry?.max_length ?? 8000 : 1000
  const plainTextPrompt = prompt && field === 'app-delivery'
  const label = prompt ? 'prompt' : 'guidance'

  useEffect(() => {
    if (!editing && restoreFocus.current) {
      restoreFocus.current = false
      editButton.current?.focus({ preventScroll: true })
    }
  }, [editing])

  function closeEditor(focus = true) {
    restoreFocus.current = focus
    setDraft(null)
  }

  async function save(guidance) {
    if (saving) return
    setSaving(true)
    try {
      const body = prompt ? { prompt: field, guidance, ...(agent && { agent }) } : { field, guidance }
      await request(fieldGuidancePath(project), { method: 'PUT', body })
      closeEditor(form.current?.contains(document.activeElement) || document.activeElement === document.body)
      reload()
      setResult({ message: guidance === null ? `Inherited ${label} restored.` : prompt ? 'Prompt saved.' : 'Guidance saved.' })
    } catch (error) {
      setResult({ error: true, message: error.message })
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="settings-guidance-row" id={rowId} aria-labelledby={headingId}>
      <div className="settings-guidance-heading">
        <h3 id={headingId} tabIndex={rowId ? -1 : undefined}>{title}</h3>
        {editable && !editing && <button ref={editButton} type="button" aria-label={`Edit ${title.toLowerCase()} ${label}`}
          onClick={() => { setDraft(entry.guidance); setResult(null) }}>Edit</button>}
      </div>
      {agentPicker && <IdentitySelect {...agentPicker} searchLabel="Search loaded agents" disabled={saving} onChange={value => {
        setDraft(null)
        setResult(null)
        agentPicker.onChange(value)
      }}>
        <option value="">Project default</option>
      </IdentitySelect>}
      {children}
      {entry?.source && <p className="report-note">{sourceLabels[entry.source]}</p>}
      {editing ? <form ref={form} className="ownership-form" data-reload-blocked={saving || draft !== entry.guidance}
        onSubmit={event => { event.preventDefault(); if (canSave) save(draft.trim()) }}>
        <label>{title} {label}
          <textarea autoFocus rows={prompt ? 9 : 3} maxLength={maxLength} value={draft} disabled={saving}
            aria-describedby={!prompt || plainTextPrompt ? helpId : undefined}
            onChange={event => { setDraft(event.target.value); setResult(null) }} />
        </label>
        {!prompt && <FieldHelp field={{ ...entry, guidance: null }} id={helpId} />}
        {plainTextPrompt && <p id={helpId}>Use plain text without links, up to {maxLength} characters.</p>}
        <div className="field-guidance-actions">
          <button type="submit" aria-disabled={!canSave}>Save {label}</button>
          <button type="button" disabled={saving} onClick={() => { closeEditor(); setResult(null) }}>Cancel</button>
          {entry.source === (agent ? 'agent' : 'project') &&
            <button type="button" aria-disabled={saving} onClick={() => save(null)}>Use inherited {label}</button>}
        </div>
      </form> : <FieldHelp field={entry} />}
      {result && <p role={result.error ? 'alert' : 'status'}>{result.message}</p>}
    </section>
  )
}

function GuidancePicker({ label, value, choices, onChange, disabled }) {
  return (
    <label className="settings-preference field-guidance-selector">
      {label}
      <span className="embedded-picker">
        <select value={value} disabled={disabled} onChange={event => onChange(event.target.value)}>
          {choices.map(([key, title]) => <option key={key} value={key}>{title}</option>)}
        </select>
        <ChevronDown size={14} aria-hidden="true" focusable="false" />
      </span>
    </label>
  )
}

export function AgentPromptSettings({ project, projects, revision, initialPrompt, active = true }) {
  const [selectedProject, setSelectedProject] = useState(null)
  const [agentSelection, setAgentSelection] = useState(null)
  const panel = useRef(null)
  const revealedPrompt = useRef(null)
  const scope = projects?.some(item => item.prefix === selectedProject) ? selectedProject : project
  const defaults = useFieldGuidance(scope, revision)
  const canTargetAgent = defaults.data?.editable && Boolean(defaults.data.prompts?.['inbox-follow-up'])
  const agent = canTargetAgent && agentSelection?.project === scope ? agentSelection.id : ''
  const assignees = useLoadedPages(canTargetAgent && active ? '/assignees' : null, { project: scope }, revision)
  const targeted = useFieldGuidance(agent ? scope : null, revision, agent)
  const agents = (assignees.data?.items || []).filter(person => person.kind === 'agent')
  useEffect(() => {
    if (!initialPrompt) revealedPrompt.current = null
    if (!active || !Object.hasOwn(promptLabels, initialPrompt) || !defaults.data?.prompts?.[initialPrompt]
      || revealedPrompt.current === initialPrompt) return
    const target = panel.current?.querySelector(`#agent-prompt-${initialPrompt} h3`)
    if (target) {
      revealedPrompt.current = initialPrompt
      target.focus({ preventScroll: true })
      target.scrollIntoView({ block: 'nearest' })
    }
  }, [active, defaults.data, initialPrompt])
  if (!scope || defaults.error?.status === 404) return null

  return (
    <section ref={panel} className="panel settings-panel" aria-labelledby="agent-prompts">
      <h2 id="agent-prompts" tabIndex={-1}>Agent prompts</h2>
      {projects?.length > 1 && <GuidancePicker label="Project for agent prompts" value={scope}
        choices={projects.map(item => [item.prefix, item.title])} onChange={setSelectedProject} />}
      <ResourceStatus resource={defaults} label="agent prompts" />
      {Object.entries(promptLabels).filter(([name]) => defaults.data?.prompts?.[name]).map(([field, title]) => {
        const canSelectAgent = canTargetAgent && field === 'inbox-follow-up'
        const target = canSelectAgent ? agent : ''
        const resource = target ? targeted : defaults
        const entry = resource.data?.prompts?.[field]
        const agentPicker = canSelectAgent ? {
          label: 'Applies to', value: agent,
          people: agents, describe: person => profileName(person.id, person),
          onChange: id => setAgentSelection({ project: scope, id }),
        } : null
        return <GuidanceRow key={`${scope}:${field}`} rowId={`agent-prompt-${field}`}
          project={scope} field={field} title={title} prompt agent={target}
          editable={Boolean(entry?.source && (resource.data.prompts_editable ?? resource.data.editable))}
          entry={entry && { guidance: entry.prompt, source: entry.source, max_length: entry.max_length }}
          reload={resource.retry} agentPicker={agentPicker}>
          {canSelectAgent && <>
            <ResourceStatus resource={assignees} label="project agents" />
            <LoadMore page={assignees} label="project agents" />
            {target && <ResourceStatus resource={targeted} label="agent Inbox follow-up prompt" />}
          </>}
        </GuidanceRow>
      })}
    </section>
  )
}

export default function FieldGuidanceSettings({ project, projects, revision }) {
  const [selectedProject, setSelectedProject] = useState(null)
  const scope = projects?.some(item => item.prefix === selectedProject) ? selectedProject : project
  const guidance = useFieldGuidance(scope, revision)
  if (!scope || guidance.error?.status === 404) return null

  return (
    <section className="panel settings-panel" aria-labelledby="writing-guidance-heading">
      <h2 id="writing-guidance-heading">Writing guidance</h2>
      {projects?.length > 1 && <GuidancePicker label="Project for writing guidance" value={scope}
        choices={projects.map(item => [item.prefix, item.title])} onChange={setSelectedProject} />}
      <ResourceStatus resource={guidance} label="writing guidance" />
      {Object.entries(fieldLabels).map(([field, title]) => {
        const entry = guidance.data?.fields?.[field]
        return entry && <GuidanceRow key={`${scope}:${field}`} project={scope} field={field} title={title}
          entry={entry} editable={guidance.data.editable} reload={guidance.retry} />
      })}
      {guidance.data?.editable && <TicketFieldSettings key={scope} project={scope} revision={revision} />}
    </section>
  )
}
