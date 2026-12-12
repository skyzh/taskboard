import React, { useEffect, useRef, useState } from 'react'
import { ArrowRight, Bell, CheckCircle2, Code2, Inbox, RotateCcw, UserRound } from 'lucide-react'
import './first-visit.css'

const answers = [
  { label: 'One day before', time: 'May 7 at 10 AM' },
  { label: 'One hour before', time: 'May 8 at 9 AM' },
]
const headings = ['Team overview', 'Your Inbox', 'Verified outcome']

function Entry({ icon: Icon, label, children }) {
  return <div className="visit-entry">
    <Icon size={20} aria-hidden="true" />
    <div><strong>{label}</strong><p>{children}</p></div>
  </div>
}

export default function FirstVisit() {
  const [step, setStep] = useState(0)
  const [answer, setAnswer] = useState(null)
  const heading = useRef(null)
  useEffect(() => {
    heading.current.focus({ preventScroll: true })
    window.scrollTo(0, 0)
  }, [step])

  function restart() {
    setAnswer(null)
    setStep(0)
  }

  return (
    <main className="first-visit">
      <header>
        <a href="../">Taskboard</a>
        <a href="./">{step === 2 ? 'Explore the full board' : 'Skip to the full board'}</a>
      </header>
      <article>
        <p className="visit-step">Interactive example · Step {step + 1} of 3</p>
        <h1 ref={heading} tabIndex={-1}>{headings[step]}</h1>
        <div className="visit-ticket">
          <Bell size={18} aria-hidden="true" />
          <span>EVENTS-7</span> Workshop reminders
        </div>
        {step === 0 && <>
          <p>You’re running a workshop on May 8 at 10 AM. Two coding agents are helping you get attendees there on time.</p>
          <Entry icon={Code2} label="Maya · Coding agent">
            Built the reminder email. Needs your input on when to send it.
          </Entry>
          <Entry icon={CheckCircle2} label="Sam · Review agent">
            Checked the registration list. All 12 attendees have an email address.
          </Entry>
          <button className="visit-primary" type="button" onClick={() => setStep(1)}>
            <Inbox size={18} aria-hidden="true" /> Open one question
          </button>
        </>}
        {step === 1 && <>
          <p>Maya saved a checkpoint on the ticket. The email includes the workshop time and meeting link.</p>
          <fieldset>
            <legend>When should attendees get the reminder?</legend>
            {answers.map(choice => <label key={choice.label}>
              <input type="radio" name="reminder" checked={answer === choice} onChange={() => setAnswer(choice)} />
              <span><strong>{choice.label}</strong><br />{choice.time}</span>
            </label>)}
          </fieldset>
          <button className="visit-primary" type="button" disabled={!answer} onClick={() => setStep(2)}>
            Answer and see the result <ArrowRight size={18} aria-hidden="true" />
          </button>
        </>}
        {step === 2 && <>
          <Entry icon={UserRound} label="Your answer">{answer.label}</Entry>
          <Entry icon={Bell} label="Maya · Schedule updated">
            Each attendee gets one reminder on {answer.time}.
          </Entry>
          <Entry icon={CheckCircle2} label="Sam · Sample check passed">
            The test schedule shows 12 reminders for 12 attendees at {answer.time}. No duplicates or missing addresses.
          </Entry>
          <a className="visit-primary" href="https://github.com/skyzh/taskboard/blob/main/docs/taskboard/PERSONAL-AGENTS.md#first-checkpoint">
            Connect an agent <ArrowRight size={18} aria-hidden="true" />
          </a>
        </>}
        <p className="visit-note">This example runs in this tab. No emails are sent or tickets changed.</p>
      </article>
      <footer>
        {step > 0 && <button type="button" onClick={restart}><RotateCcw size={16} aria-hidden="true" /> Restart</button>}
        <a href="./#/reports?tour=1">Take the full tour</a>
      </footer>
    </main>
  )
}
