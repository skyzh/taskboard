import React from 'react'
import { AskMetadata } from './AskCapacity.jsx'
import { RequestTags } from './RequestFilters.jsx'
import RequestKind from './RequestKind.jsx'
import { InlineProfile, profileName } from './shared.jsx'

export function RequestMetadata({ kind, hasChoices, receipt, time, children }) {
  return <>
    {kind && <RequestKind kind={kind} hasChoices={hasChoices} />}
    {receipt}
    {time}
    {children}
  </>
}

export function TicketAskMetadata({ row, tags = row.tags }) {
  if (!row.effort && !row.urgency_level && !tags?.length) return null
  return <p className="event-meta">
    <AskMetadata row={row} />
    <RequestTags tags={tags} />
  </p>
}

export function RequestParticipant({ identity, profile, fallback, className, nameClassName, showAvatar = true, standalone }) {
  const name = profileName(identity, profile) || fallback
  if (!name) return null
  const participant = <InlineProfile name={name} kind={profile?.kind} avatarUrl={profile?.avatar_url}
    className={className} nameClassName={nameClassName} showAvatar={showAvatar} />
  return standalone ? <p className="event-meta">{participant}</p> : participant
}
