import assert from 'node:assert/strict'
import test from 'node:test'
import { deferralDeadline, deferralPreset, previewCustomDeferral } from './inboxDeferrals.js'
import { createTimeZoneFormatters } from './timeZone.js'

test('hour presets use elapsed time across a DST jump', () => {
  const beforeJump = Date.parse('2026-03-08T09:30:00Z')
  for (const [hours, expected] of [['1', '10'], ['3', '12'], ['6', '15']]) {
    assert.deepEqual(deferralPreset(hours, beforeJump), { at: `2026-03-08T${expected}:30:00Z` })
  }
})

test('calendar presets keep Pacific dates and choose the next Monday', () => {
  const sundayPacific = Date.parse('2026-03-09T03:00:00Z')
  assert.deepEqual(deferralPreset('tomorrow', sundayPacific), { date: '2026-03-09' })
  assert.deepEqual(deferralPreset('next-week', sundayPacific), { date: '2026-03-09' })
  assert.deepEqual(deferralPreset('next-week', Date.parse('2026-03-09T17:00:00Z')), { date: '2026-03-16' })
})

test('custom previews use the selected time zone and reject a skipped or repeated hour', () => {
  const pacific = createTimeZoneFormatters('America/Los_Angeles')
  const india = createTimeZoneFormatters('Asia/Kolkata')
  assert.equal(previewCustomDeferral('2026-11-01T17:30', pacific.formatLocalInput), Date.parse('2026-11-02T01:30:00Z'))
  assert.equal(previewCustomDeferral('2026-11-01T17:30', india.formatLocalInput), Date.parse('2026-11-01T12:00:00Z'))
  assert.equal(previewCustomDeferral('2026-03-08T02:30', pacific.formatLocalInput), null)
  assert.equal(previewCustomDeferral('2026-11-01T01:30', pacific.formatLocalInput), null)
})

test('an Ask becomes due at its timestamp or midnight Pacific', () => {
  assert.equal(deferralDeadline('2027-03-14'), Date.parse('2027-03-14T08:00:00Z'))
  assert.equal(deferralDeadline('2027-03-15'), Date.parse('2027-03-15T07:00:00Z'))
  assert.equal(deferralDeadline('2027-03-14T10:30:00Z'), Date.parse('2027-03-14T10:30:00Z'))
})
