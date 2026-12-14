# Diagnose a refresh on a designated development board

With no configuration, the session omits `ongoing_trace` and both trace methods return 404.
Use only during an approved, attended dev capture. There is no third-party collector.

Set `TASKS_DEV_ONGOING_TRACE` for the designated process at startup as a JSON object.
Match `board_url` to the exact configured HTTPS board URL including its mount and without a trailing slash.
Set `server_id` to the configured Raft server, `viewer_subject` to the approved human's Raft subject,
`build` to the installed 40-character commit, and `expires_at` to an ISO UTC timestamp at most 15 minutes ahead.
A missing or mismatched release disables the capture.

Verify the approved browser session returns the expected origin, expiry and build.
Only that viewer can submit or read batches at `api/v1/reports/ongoing-trace` under the board mount.
Use the same-origin browser session. Never copy a session credential.
GET returns `batches` for this worker. Group by page, then order by sequence and monotonic milliseconds.
Join request phases by generation, source and request. Compare the received aliases with the applied
and committed visible aliases. A missing phase can mean a dropped batch.
Do not infer that an unobserved request was never sent.

The endpoint limits each POST to 16 KiB and 32 events. The worker accepts up to 1,024 events total.
Row arrays hold up to 256 opaque page-local integers. Never use ticket numbers or persistent identifiers.
The buffer lives in memory and is cleared at expiry or worker exit. A restart loses the capture.
To disable early, remove the setting and restart the designated worker through normal change control.
Verify a fresh session omits the field and GET and POST return 404. Do not persist raw batches.
