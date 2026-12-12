import React from 'react'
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

export function RequestParticipant({ identity, profile, fallback, className, nameClassName, showAvatar = true, standalone }) {
  const name = profileName(identity, profile) || fallback
  if (!name) return null
  const participant = <InlineProfile name={name} kind={profile?.kind} avatarUrl={profile?.avatar_url}
    className={className} nameClassName={nameClassName} showAvatar={showAvatar} />
  return standalone ? <p className="event-meta">{participant}</p> : participant
}
