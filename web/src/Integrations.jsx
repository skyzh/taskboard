import React, { useContext, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import taskSessionPrompt from '../../docs/taskboard/prompts/v1/AGENTS.md?raw'
import handoffPrompt from '../../docs/taskboard/prompts/v1/automated-handoff.md?raw'
import factoryPrompt from '../../docs/taskboard/prompts/v1/ai-factory.md?raw'
import localDriPrompt from '../../docs/taskboard/prompts/v1/local-dri.md?raw'
import projectDriPrompt from '../../docs/taskboard/prompts/v1/project-dri.md?raw'
import teamDriPrompt from '../../docs/taskboard/prompts/v1/team-dri.md?raw'
import { isBackendError } from './boardAvailability.js'
import { BoardOutageContext } from './BoardOutage.jsx'
import IntegrationDiagram from './IntegrationDiagram.jsx'
import TeamDriEnrollment from './TeamDriEnrollment.jsx'
import { request, useResource } from './data.js'
import { CopyPrompt } from './PersonalCodex.jsx'
import { projectHref } from './projectScope.js'
import { ResourceStatus, useSignInHref } from './shared.jsx'

const docs = 'https://github.com/skyzh/taskboard/blob/main/docs/taskboard/'
const guide = docs + 'PERSONAL-AGENTS.md'

const instructionsPath = '/personal-agents/publishing-instructions'
const registrationsPath = '/personal-agents/local-dris'
const instructionLimit = 8000

const workflows = [
  {
    id: 'task-session', label: 'Task sessions', file: 'AGENTS.md', prompt: taskSessionPrompt,
    description: 'Use your existing local Codex session or another supported runtime. It connects with your approved human access and records progress under your name in the ticket’s Activity.',
    setup: 'Copy the prompt for a session or add the AGENTS.md example to your repository. On an enabled trusted tailnet, use direct HTTPS. For signed access, get the Tasks CLI from your team’s approved checkout or source archive. No background process is needed.',
    example: 'Verify my board, project and identity. Open or reuse a ticket I own to review the README setup steps. Start it if needed. Compare the README with the dependency files and save a checkpoint with evidence and the next step. Verify my account, then send me one Question on the ticket. Should we document local setup or shared installation first? Return the ticket link. Leave files unchanged.',
  },
  {
    id: 'automated-handoff', label: 'Automated handoffs', file: 'automated-handoff.md', prompt: handoffPrompt,
    description: 'A local watcher picks up a linked ask marked ready and starts a read-only Codex session to handle it. The watcher records when work starts and the result on the same ask under the registered Local DRI.',
    setup: 'Use Python 3.11 or later, a signed-in Codex CLI, and the reviewed Taskboard checkout. Approve Tasks CLI access, verify the registered Local DRI, and start the local watcher before sending an ask.',
    example: 'Have the configured requester send an ask marked ready to check the release export. Open the linked ask to check when work started, read the result or blocker, and acknowledge it.',
  },
  {
    id: 'ai-factory', label: 'Existing AI factory', file: 'ai-factory.md', prompt: factoryPrompt,
    description: 'Keep your existing coordinator and workers. The coordinator reads work and knowledge in Taskboard and records worker evidence under its verified reporting identity.',
    setup: 'Connect the existing coordinator through the approved Tasks CLI or a supported signed adapter. Verify which identity and project it can act in before assigning work. Configure unattended intake separately if needed.',
    example: 'Have the coordinator read the project’s knowledge before investigating failed exports. Save or stage a verified export finding with its source link. Track the ongoing failure on a ticket where teammates can find its owner, latest checkpoint, and evidence.',
  },
  {
    id: 'local-dri', label: 'Local DRI', file: 'local-dri.md', prompt: localDriPrompt,
    description: 'Start your local agent with its registered Local DRI ID and signed Tasks access. It reads its assigned queue and reports under its own name. Verify progress on the ticket in Activity.',
    setup: 'Until registration is available, use Task sessions with approved human access. A registered Local DRI can start an assigned ticket locally. Incoming asks from agents require a running watcher.',
    example: 'Start the registered Local DRI on its assigned release checklist ticket. Open Activity to check when work started and how the checklist is progressing before handing the same ticket to another session.',
  },
  {
    id: 'project-dri', label: 'Project DRI', file: 'project-dri.md', prompt: projectDriPrompt,
    description: 'Use your own agent to manage an ongoing area of work. It resumes assigned tickets across sessions under an approved human profile or a registered Local DRI.',
    setup: 'Use an approved Tasks CLI connection, then have the project manager confirm the reporting identity’s eligibility and assign the first ticket. Start the session when you are ready to pick up work.',
    example: 'Assign the weekly export to the same verified owner. The next session reads recent ticket activity and project knowledge before continuing and records the outcome on that ticket.',
  },
  {
    id: 'raft-dri', label: 'Team DRI', file: 'team-dri.md', prompt: teamDriPrompt,
    description: 'Give a team agent its own Taskboard identity so it can take responsibility for project tickets and report results.',
    setup: 'Use the agent’s signed Raft identity or an enrollment credential issued for the agent by a project owner. Confirm the board and identity before assigning work.',
    example: 'From a release ticket you own, ask an eligible Team DRI to verify staging. Taskboard records who sent the request and which agent reported the result.',
  },
]

function WorkflowPrompt({ text, session }) {
  const login = useSignInHref('#integrations')
  const human = session.data?.actor?.kind === 'human' && !session.error
  const resource = useResource(human ? instructionsPath : null)
  const [confirmed, setConfirmed] = useState(null)
  const [draft, setDraft] = useState(null)
  const [saving, setSaving] = useState(false)
  const [feedback, setFeedback] = useState(null)
  const editor = useRef(null)
  const saved = confirmed ?? resource.data?.instructions ?? ''
  const instructions = draft ?? saved
  const outdated = resource.error?.status === 404
  const canSave = human && !outdated
  const tooLong = canSave && Array.from(instructions).length > instructionLimit
  const prefix = instructions.trim()
  const prompt = text && (prefix
    ? `Apply these publishing instructions before writing to Taskboard. They take precedence over the workflow below. Continue excluded work privately and omit its tickets, updates, and evidence links from Taskboard.\n\n${prefix}\n\n${text}`
    : text)

  async function save(value, message, button) {
    setSaving(true)
    setFeedback(null)
    try {
      const result = await request(instructionsPath, { method: 'PUT', body: { instructions: value } })
      setConfirmed(result.instructions)
      setDraft(null)
      setFeedback({ text: message })
      if (document.activeElement === button || document.activeElement === document.body) {
        editor.current?.focus({ preventScroll: true })
      }
    } catch (error) {
      setFeedback({ text: error.message, error: true })
    } finally {
      setSaving(false)
    }
  }

  if (session.pending && !session.data) return <ResourceStatus resource={session} label="your session" />
  if (!resource.data && (resource.pending || (resource.error && !outdated))) {
    return <ResourceStatus resource={resource} label="publishing instructions" />
  }

  return (
    <>
      {resource.error && !outdated && <ResourceStatus resource={resource} label="publishing instructions" />}
      <label className="integration-publishing-instructions">
        Publishing instructions (optional)
        <textarea ref={editor} rows={3} value={instructions} readOnly={saving}
          aria-describedby="publishing-instructions-help"
          aria-invalid={tooLong || undefined}
          data-reload-blocked={saving || (draft !== null && draft !== saved)}
          placeholder="For example, keep security-related work outside Taskboard."
          onChange={event => { setDraft(event.target.value); setFeedback(null) }} />
      </label>
      <p id="publishing-instructions-help">
        {outdated ? 'Update this board to save instructions across sessions.'
          : human ? 'Saved instructions are available the next time you sign in.'
            : session.data?.sign_in_available
              ? <><a href={login}>Sign in</a> to save instructions across sessions.</>
              : 'Instructions entered here are included in the copied prompt for this page.'}
      </p>
      {canSave && (
        <div className="integration-instruction-actions">
          <button type="button" disabled={saving || instructions === saved || tooLong}
            onClick={event => save(instructions, 'Publishing instructions saved.', event.currentTarget)}>Save instructions</button>
          {saved && <button type="button" disabled={saving}
            onClick={event => save('', 'Saved publishing instructions cleared.', event.currentTarget)}>Clear saved instructions</button>}
        </div>
      )}
      {tooLong && <p role="alert">Use 8,000 characters or fewer to save these instructions.</p>}
      {feedback && <p role={feedback.error ? 'alert' : 'status'}>{feedback.text}</p>}
      {prompt && <CopyPrompt key={prompt} prompt={prompt} collapsible />}
    </>
  )
}

function LocalRegistrationForm({ projects, project, reload }) {
  const [name, setName] = useState('')
  const [scope, setScope] = useState(project || '')
  const [saving, setSaving] = useState(false)
  const [feedback, setFeedback] = useState(null)
  const canRegister = name.trim() && projects.some(item => item.prefix === scope)

  async function register(event) {
    event.preventDefault()
    if (saving || !canRegister) return
    setSaving(true)
    setFeedback(null)
    try {
      await request(registrationsPath, { body: { name: name.trim(), project: scope } })
      setName('')
      setFeedback({ text: 'Local DRI registered. Choose it as the reporting identity for local work to get its prompt.' })
      reload()
    } catch (error) {
      setFeedback({ error: true, text: error.message })
    } finally {
      setSaving(false)
    }
  }

  return (
    <form className="profile-form integration-registration-form" id="local-dri-registration"
      data-reload-blocked={Boolean(saving || name)} onSubmit={register}>
      <label>Name<input value={name} maxLength={80} onChange={event => setName(event.currentTarget.value)} required /></label>
      <label>
        Project for the Local DRI
        <select value={scope} onChange={event => setScope(event.currentTarget.value)} required>
          <option value="">Choose a project</option>
          {projects.map(item => <option key={item.prefix} value={item.prefix}>{item.title}</option>)}
        </select>
      </label>
      <button type="submit" disabled={saving || !canRegister}>{saving ? 'Registering…' : 'Register'}</button>
      {feedback && <p role={feedback.error ? 'alert' : 'status'}>{feedback.text}</p>}
    </form>
  )
}

function WorkflowGuide({ board, project, projects, onProjectChange, session, access, revision, workflowId, canEnrollTeam }) {
  const actor = session.error ? null : session.data?.actor
  const human = actor?.kind === 'human'
  const [selected, setSelected] = useState(() => workflows.find(
    item => item.id === (workflowId === 'team-dri' ? 'raft-dri' : workflowId),
  )?.id ?? workflows[0].id)
  const [identityId, setIdentityId] = useState('')
  const [registrationOpen, setRegistrationOpen] = useState(false)
  const [savingDestination, setSavingDestination] = useState(false)
  const [destinationFeedback, setDestinationFeedback] = useState(null)
  const registrationResource = useResource(human ? registrationsPath : null, revision)
  const outage = useContext(BoardOutageContext)
  const registrationUnavailable = outage && isBackendError(registrationResource.error)
  const registrations = registrationResource.data?.local_dris || []
  const identity = registrations.find(item => item.id === identityId)
  const unavailableIdentity = Boolean(identityId && !identity)
  const destination = identity?.human_questions
  const supportsDestination = destination === 'local_prompt' || destination === 'taskboard'
  const destinationPending = savingDestination || registrationResource.pending
  const destinationReadbackPending = registrationResource.pending && destinationFeedback?.destination !== undefined
    && destinationFeedback.id === identity?.id && destinationFeedback.destination !== destination
  const promptProject = identity?.project || (unavailableIdentity ? undefined : project)
  const workflow = workflows.find(item => item.id === selected)
  const teamProject = projects?.find(item => item.prefix === project)
  const mayEnrollSelectedProject = canEnrollTeam && teamProject?.can_manage_team_dri_enrollments === true
  const questionInstructions = destination === 'taskboard'
    ? [
        `To request a decision on an in-progress ticket you own, use \`tasks --shared --url ${board} --local-dri ${identity.id} assign-human TICKET "Question" --option "First choice" --option "Second choice"\`.`,
        `Omit \`--on\` for your creator or use \`--on PERSON\` for another eligible human.`,
        `With signed HTTP, use \`advance-task\` with \`transition: assign-human\`, a JSON-encoded \`options\` array, and optional \`on\` or \`on_name\`.`,
        `For a nonblocking question, use signed \`raise-attention\` with the ticket, reason, options, and optional recipient ID.`,
        `Taskboard adds Other for a written answer. Read the decision when the ticket is ready again.`,
      ].join(' ')
    : 'Ask your creator through the runtime’s local question prompt.'
  const versionedPrompt = workflow.prompt.trim().replace('<BOARD_HTTPS_URL>', () => board)
    .replace('<PROJECT>', promptProject || '<PROJECT>')
    .replace('<ACTION_MANIFEST_URL>', () => new URL('.well-known/raft-agent-manifest.json', board).href)
    .replace('<QUESTION_INSTRUCTIONS>', () => questionInstructions)
  const identityPrompt = identity && [
    `Use the verified Local DRI "${identity.name}" for project ${identity.project}. Its ID is ${identity.id}.`,
    `Verify it with tasks --shared --url ${board} --local-dri ${identity.id} context before writing.`,
  ].join(' ')
  const text = identityId && (unavailableIdentity || savingDestination || destinationReadbackPending || registrationResource.error)
    ? null : identityPrompt ? `${identityPrompt}\n\n${versionedPrompt}` : versionedPrompt

  async function saveDestination(value) {
    setSavingDestination(true)
    setDestinationFeedback(null)
    try {
      await request(`${registrationsPath}/${encodeURIComponent(identity.id)}`, {
        method: 'PUT', body: { human_questions: value },
      })
      registrationResource.retry()
      setDestinationFeedback({ id: identity.id, destination: value, text: 'Question destination saved.' })
    } catch (error) {
      setDestinationFeedback({ id: identity.id, text: error.message, error: true })
    } finally {
      setSavingDestination(false)
    }
  }
  return (
    <>
      <h3 id="agent-workflow">Choose an agent workflow</h3>
      <p>Bring your own agent and connect it with approved Taskboard access.</p>
      <ul className="integration-paths" aria-labelledby="agent-workflow" role="list">
        {workflows.map(item => <li key={item.id}>
          <button type="button" aria-pressed={selected === item.id} aria-controls="agent-workflow-details"
            onClick={() => {
              setSelected(item.id)
              if (item.id !== 'local-dri' && item.id !== 'project-dri') setIdentityId('')
            }}>{item.label}</button>
        </li>)}
      </ul>
      {human && workflow.id !== 'raft-dri' && (
        <div className="integration-identity">
          <label className="settings-preference">
            Reporting identity for local work
            <select value={identityId} onChange={event => {
              const id = event.currentTarget.value
              setIdentityId(id)
              if (selected !== 'project-dri') setSelected(id ? 'local-dri' : 'task-session')
            }}>
              <option value="">Human</option>
              {unavailableIdentity && <option value={identityId} disabled>Selected Local DRI unavailable</option>}
              {registrations.map(item => <option key={item.id} value={item.id}>{item.name} · {item.project}</option>)}
            </select>
          </label>
          {(!registrationUnavailable || !identityId || identity) && <p>{!identityId
            ? 'Human reports activity under your profile, with the time it was reported. Unattended agent asks go to an eligible DRI.'
            : registrationResource.pending && !registrationResource.data && !registrationResource.retryError ? 'Checking watcher readiness…'
              : (registrationResource.error && !registrationUnavailable) || unavailableIdentity ? 'The selected Local DRI could not be verified.'
                : identity.watcher_ready
                  ? 'At the last check, the watcher was ready for its configured requester in this project.'
                  : 'Set up the watcher before sending this Local DRI an ask from another agent.'}
          </p>}
          {identity && <p className="integration-dri-id">Local DRI ID <code>{identity.id}</code></p>}
          {supportsDestination && (
            <>
              <label className="settings-preference">
                Where this Local DRI asks you
                <select value={destination} aria-describedby="question-destination-help"
                  disabled={destinationPending || Boolean(registrationResource.error)}
                  onChange={event => saveDestination(event.currentTarget.value)}>
                  <option value="local_prompt">In the local session</option>
                  <option value="taskboard">In the Taskboard Inbox</option>
                </select>
              </label>
              <p id="question-destination-help">Taskboard questions go to the person who registered this Local DRI by default. The DRI can choose another eligible human.</p>
              {savingDestination && <p role="status">Saving question destination…</p>}
              {!savingDestination && destinationFeedback?.id === identity.id
                && (destinationFeedback.error || destinationFeedback.destination === destination)
                && (!registrationResource.error || registrationUnavailable) &&
                <p role={destinationFeedback.error ? 'alert' : 'status'}>{destinationFeedback.text}</p>}
            </>
          )}
          {registrationResource.error?.status === 404
            ? <p className="integration-setup-note">Local DRI registration is pending on this board.</p>
            : <ResourceStatus resource={registrationResource} label="Local DRIs" />}
          {registrationResource.data && projects?.length > 0 && (
            <button type="button" aria-expanded={registrationOpen} aria-controls="local-dri-registration"
              onClick={() => setRegistrationOpen(value => !value)}>Register Local DRI</button>
          )}
          {registrationOpen && projects?.length > 0 &&
            <LocalRegistrationForm projects={projects} project={project} reload={registrationResource.retry} />}
        </div>
      )}
      {projects?.length > 0 && (
        <label className="settings-preference integration-project">
          {workflow.id === 'raft-dri' ? 'Project' : 'Project for the prompt'}
          <select value={promptProject || ''} disabled={Boolean(identityId)}
            onChange={event => onProjectChange(event.currentTarget.value)}>
            <option value="">Choose a project</option>
            {projects.map(item => <option key={item.prefix} value={item.prefix}>{item.title}</option>)}
          </select>
        </label>
      )}
      <section id="agent-workflow-details" aria-labelledby="agent-workflow-path">
        <h3 id="agent-workflow-path">{workflow.label}</h3>
        <p>{workflow.description}</p>
        {workflow.id === 'task-session' && <p>
          No tickets yet? Choose a project where you can create tickets. Copy the agent prompt below.
          Adapt this example to work you authorize, then verify the checkpoint in Activity and answer in Inbox.{' '}
          <BoardLink href={`${guide}#first-checkpoint`}>Check the first steps</BoardLink>.
        </p>}
        <dl className="integration-path-details">
          <dt>Example</dt>
          <dd>
            <p>{workflow.example}</p>
            {workflow.id === 'raft-dri' && <p>If the DRI sends a release decision, open{' '}
              <BoardLink href={projectHref('#inbox?type=question', promptProject || 'all')}>Inbox Questions</BoardLink>.
              Choose <strong>Ship now</strong>, <strong>Wait for a rerun</strong>, or <strong>Other</strong> to write your own answer.
              Open the decision receipt in History to return to the ticket.</p>}
          </dd>
          <dt>Set up</dt>
          <dd>
            <p>{workflow.id === 'local-dri' && registrationResource.data
              ? <>Use the approved Tasks CLI to sign in, then pass your registered ID with <code>--local-dri</code>.
                Follow the <BoardLink href={docs + 'LOCAL-DRI.md'}>Local DRI setup and stop steps</BoardLink>.</>
              : workflow.setup}</p>
            {workflow.id === 'raft-dri' && <>
              <p><strong>Raft sign-in.</strong> On the Raft Computer, use the reviewed checkout and run <code>tasks --shared context</code>.</p>
              <p><strong>Taskboard sign-in.</strong> Ask the project owner for the enrollment ID and one-time credential. Run the following command and pass the credential through standard input.</p>
              <p className="cli-login-command"><code>tasks --url {board} --team-dri ENROLLMENT_ID login --claim-stdin</code></p>
              <p>Configure automatic Ready delivery separately if the agent needs it.</p>
            </>}
            {workflow.id === 'automated-handoff' && <p className="integration-setup-note">
              <BoardLink href={docs + 'LOCAL-HANDOFF-WATCHER.md'}>Install, verify, and stop the local handoff watcher</BoardLink>.
            </p>}
          </dd>
        </dl>
        <IntegrationDiagram mode={workflow.id} destination={destination}
          localRegistrationUnavailable={registrationResource.error?.status === 404} />
        {workflow.id === 'raft-dri' && mayEnrollSelectedProject && (
          <section aria-label="Team DRI enrollment" className="integration-prompt-section">
            <h4>Enroll with Taskboard</h4>
            <TeamDriEnrollment project={teamProject} board={board} revision={revision} />
          </section>
        )}
        {workflow.id === 'task-session' && (access.data?.mode === 'tailnet'
          ? <p>This device can use the board’s trusted-tailnet access.</p>
          : access.data?.mode === 'login_required' && <>
            <p>To sign in, run this command and approve it in your browser.</p>
            <p className="cli-login-command"><code>tasks --shared --url {board} login</code></p>
          </>)}
        <p className="integration-guide-link">
          <BoardLink href={`${guide}#${workflow.id}`}>Read the setup guide</BoardLink>
          <BoardLink href={`${docs}prompts/v1/${workflow.file}`}>Open v1 prompt file</BoardLink>
        </p>
        <section className="integration-prompt-section" aria-labelledby="integration-prompt">
          <h4 id="integration-prompt">Agent prompt</h4>
          <p>The copied prompt includes this board’s URL, {promptProject ? 'the selected project' : 'a project placeholder'},
            access guidance, and any publishing instructions you enter.</p>
          {identity &&
            <p>The prompt includes the selected Local DRI identity and its question route.</p>}
          {!promptProject && !unavailableIdentity && <p>Replace <code>&lt;PROJECT&gt;</code> with your project prefix before using the prompt.</p>}
          <WorkflowPrompt key={actor?.id ?? 'unsigned'} text={text} session={session} />
        </section>
      </section>
    </>
  )
}

function CliSignIn({ challenge, session }) {
  const [pending, setPending] = useState(false)
  const [approved, setApproved] = useState(false)
  const [error, setError] = useState(null)
  const human = session.data?.actor?.kind === 'human'
  const login = useSignInHref(`#integrations?cli=${challenge}`)
  const signIn = session.data?.sign_in_available || session.error?.status === 401

  async function approve() {
    setPending(true)
    setError(null)
    try {
      await request('/personal-agents/cli-authorize', { body: { challenge } })
      setApproved(true)
    } catch (failure) {
      setError(failure.message)
    } finally {
      setPending(false)
    }
  }

  return (
    <section className="panel settings-panel" aria-labelledby="cli-sign-in">
      <h2 id="cli-sign-in">Approve CLI sign-in</h2>
      {approved ? <p role="status">Approved. Return to the terminal to finish signing in.</p> : <>
        <p>Make sure this code matches your terminal before approving.</p>
        <p className="cli-sign-in-code"><code>{challenge.slice(0, 8).toUpperCase()}</code></p>
        {human ? <button type="button" disabled={pending} onClick={approve}>
          {pending ? 'Approving…' : 'Approve sign-in'}
        </button> : signIn ? <a href={login}>Sign in to approve</a>
          : session.pending || session.error ? <ResourceStatus resource={session} label="your session" />
            : <p>A signed-in person must approve this request.</p>}
        {error && <p role="alert">{error}</p>}
      </>}
    </section>
  )
}

export default function Integrations({ session: sessionResource, project, projects, onProjectChange, revision, workflowId = null, challenge = null, preview = false }) {
  const outage = useContext(BoardOutageContext)
  const session = outage && sessionResource.data && isBackendError(sessionResource.error)
    ? { ...sessionResource, error: null } : sessionResource
  const access = useResource(challenge === null ? '/personal-agents/access' : null)
  const board = preview ? 'https://board.example/tasks/' : new URL('./', document.baseURI).href
  const canEnrollTeam = !preview && !sessionResource.lastError && !sessionResource.error && Boolean(sessionResource.data?.actor)
  return (
    <section className={challenge === null ? 'settings integrations integrations-setup' : 'settings integrations'}
      aria-labelledby="integrations">
      <div className="page-heading"><h1 id="integrations" tabIndex={-1}>Integrations</h1></div>
      {challenge !== null ? /^[a-f0-9]{64}$/.test(challenge)
        ? <CliSignIn key={`${challenge}:${session.data?.actor?.id || ''}`} challenge={challenge} session={session} />
        : <p role="alert">This sign-in link is invalid. Start sign-in again from the terminal.</p>
        : <section className="panel settings-panel" aria-labelledby="personal-agents">
          <h2 id="personal-agents">Onboard your agent</h2>
          <p>Connect an agent to post ticket updates, share results, and save useful knowledge for later. A DRI is the person or agent responsible for the work.</p>
          <WorkflowGuide key={JSON.stringify([session.error ? null : session.data?.actor?.id ?? null, workflowId])}
            board={board} project={project} projects={projects} onProjectChange={onProjectChange}
            session={session} access={access} revision={revision} workflowId={workflowId} canEnrollTeam={canEnrollTeam} />
        </section>}
    </section>
  )
}
