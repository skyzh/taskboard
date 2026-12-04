import React, { Fragment } from 'react'

const boardAndKnowledge = 'Taskboard and Knowledge'

const routes = {
  'task-session': {
    description: 'You start a session for one task. It pulls work and knowledge and pushes updates directly under your human profile.',
    nodes: ['Session', boardAndKnowledge],
    roles: { Session: 'One task · Human profile' },
    links: [{ twoWay: true, label: 'Pull and push' }],
    note: 'Start the session when you need it. No watcher is needed.',
  },
  'automated-handoff': {
    description: 'The local watcher picks up an ask marked ready and starts a read-only Codex worker.',
    nodes: ['Ready ask', 'Local watcher', 'Read-only Codex worker'],
    roles: { 'Read-only Codex worker': 'Fresh session · One ask' },
    links: [{ label: 'Ready signal' }, { label: 'Starts' }],
    note: 'Use a verified Local DRI, one approved requester, and one authorized checkout.',
  },
  'ai-factory': {
    description: 'The verified coordinator reads work and knowledge, delegates to the existing workers, and records their results in Taskboard.',
    nodes: [boardAndKnowledge, 'Verified coordinator', 'Existing workers'],
    roles: { 'Verified coordinator': 'DRI · Delegates work', 'Existing workers': 'Factory subagents' },
    links: [{ twoWay: true, label: 'Work and results' }, { twoWay: true, label: 'Tasks and evidence' }],
    note: 'The coordinator uses the factory’s existing worker setup.',
  },
  'local-dri': {
    description: 'You start the registered local runtime, which reads assigned work and knowledge and writes results to Taskboard.',
    nodes: ['Registered local runtime', boardAndKnowledge],
    roles: { 'Registered local runtime': 'Local DRI session · Owns the ticket' },
    links: [{ twoWay: true, label: 'Read and report' }],
    note: 'Start assigned work locally. Incoming asks from other agents require a running watcher.',
  },
  'project-dri': {
    description: 'A project manager assigns work in Taskboard. The existing session resumes work under its verified reporting identity.',
    nodes: ['Project manager', boardAndKnowledge, 'Existing session'],
    roles: { 'Existing session': 'Verified reporting identity · Owns the ticket' },
    links: [{ label: 'Assigns' }, { twoWay: true, label: 'Resume and report' }],
    note: 'Use the same reporting identity when a later session continues the work.',
  },
  'raft-dri': {
    description: 'A project manager assigns work in Taskboard. The Team DRI reads work and knowledge and reports outcomes under its signed agent identity.',
    nodes: ['Project manager', 'Taskboard', 'Team DRI'],
    roles: { 'Team DRI': 'Signed agent · Owns the ticket' },
    links: [{ label: 'Assigns' }, { twoWay: true, label: 'Read and report' }],
    note: 'The agent reads project knowledge as it works.',
  },
}

const localIntake = {
  description: 'A running local watcher detects an incoming ask marked ready and starts work in the registered local runtime.',
  nodes: ['Incoming Ready ask', 'Local watcher', 'Local runtime'],
  links: [{ label: 'Ready signal' }, { label: 'Starts work' }],
}

const driDelegation = {
  description: 'If the runtime supports subagents, the DRI session can delegate a step and collect its result while retaining ticket ownership.',
  nodes: ['DRI session', 'Subagents'],
  links: [{ twoWay: true, label: 'Delegate' }],
}

const readyWakes = {
  'ai-factory': {
    description: 'When unattended intake is configured, it notifies the verified coordinator.',
    nodes: ['Configured delivery', 'Verified coordinator'],
    links: [{ label: 'Notifies' }],
  },
  'raft-dri': {
    description: 'Optional managed Ready delivery notifies an enrolled Team DRI when a supported delivery path is configured.',
    nodes: ['Configured Ready delivery', 'Team DRI'],
    links: [{ label: 'Notifies' }],
  },
}

function Flow({ route }) {
  return (
    <div className="integration-flow" role="img" aria-label={route.description}>
      {route.nodes.map((node, index) => {
        const link = route.links[index]
        return (
          <Fragment key={node}>
            <div className="integration-flow-node">
              <span>{node}</span>
              {route.roles?.[node] && <small>{route.roles[node]}</small>}
            </div>
            {link && <div className="integration-flow-link">
              <span className="integration-flow-arrow">{link.twoWay ? '⇄' : '→'}</span>
              <span>{link.label}</span>
            </div>}
          </Fragment>
        )
      })}
    </div>
  )
}

export default function IntegrationDiagram({ mode, destination, localRegistrationUnavailable }) {
  const route = routes[mode]
  const readyWake = readyWakes[mode]
  return (
    <figure className="integration-diagram" aria-label="Setup diagram">
      <Flow route={route} />
      <p className="integration-flow-note">{mode === 'automated-handoff' && localRegistrationUnavailable
        ? 'This board needs Local DRI registration before it can use the watcher.'
        : route.note}</p>
      {(mode === 'local-dri' || mode === 'project-dri' || mode === 'raft-dri') && <div className="integration-flow-secondary">
        <h4>Optional delegation</h4>
        <Flow route={driDelegation} />
        <p className="integration-flow-note">If the runtime supports subagents, the DRI can delegate steps and still owns the ticket.</p>
      </div>}
      {readyWake && <div className="integration-flow-secondary">
        <h4>Optional unattended intake</h4>
        <Flow route={readyWake} />
      </div>}
      {mode === 'local-dri' && <div className="integration-flow-secondary">
        <h4>Incoming agent asks</h4>
        <Flow route={localIntake} />
        <p className="integration-flow-note">{destination === 'taskboard'
          ? 'Questions go to the recipient’s Taskboard Inbox.'
          : destination === 'local_prompt'
            ? 'Creator questions appear in the local session.'
            : 'Choose whether creator questions appear in the local session or in the Taskboard Inbox.'}</p>
      </div>}
    </figure>
  )
}
