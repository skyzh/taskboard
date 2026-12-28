# Assess a stalled experiment offline

From the repository root with Python 3.11 or later, run

```sh
dir=tools/examples/experiment_report
python3 -B "$dir/report.py" < "$dir/example.json"
python3 -B -m unittest discover -s "$dir" -v
```

The example is synthetic. The owner stopped CPU tuning at second 2700 after two undersized attempts. Neither counts as a measured flat round. At 86400 both metrics reached their time limit on the evidence then available. A cold latency improvement effective at 3600 arrived at 86401. The corrected cold deadline is 90000. The CPU assessment and explicit decision remain. Inception cost review is missing. The supplied CPU costs leave 0.6 percentage points outside the sender. Labor and money are unknown.

## Prepare one private input

Use the example as a template for a complete normalized episode. Keep the file and its output within the authorized project. No installation, account or network is required.

- Project, ticket and episode identify one report. Supply a fixed owner and stable metric definitions. All times are seconds on one clock. Set start to the agreed anchor, as_of to the observation time and optionally previous_as_of to an earlier observation. Each evidence ID identifies one immutable record. Repeated JSON keys are rejected at every depth. Duplicate comparisons ignore object key order but preserve parsed types, including booleans, integers and floats. The at field is effective time and received is first known time. Only evidence known by each observation contributes to its assessment.
- Use lower-is-better metrics with a unit, comparable starting baseline or null, recipe and minimum counts. Every metric specification and final requires a nonblank string recipe ID. IDs must match exactly, including case and surrounding whitespace. Different valid IDs make the final inconclusive. A final requires confirmed live and matched flags, the same recipe, sufficient counts and a nonnegative value. These flags in the example simulate provenance. Validate the evidence independently. A missing baseline or insufficient evidence leaves the round inconclusive and the clock running.
- Assign a stable round per intervention per metric. Samples never count. Supply one authoritative final per round. Repeated final receipts must agree on all fields except receipt ID and receipt time. Different rounds need distinct effective times. A strictly lower value resets only that metric. Two comparable equal or worse rounds since the last improvement trigger a stall. Inconclusive rounds leave the count unchanged. The first of that trigger and 24 hours wins, with time winning ties.
- Record explicit decisions separately with their original time, metric and note. Review evidence identifies reviewer, independent status and scope. Use inception_code, inception_cost and stall separately. Scope and independence require prior verification. The owner cannot certify their own review. Gaps reflect missing proof as of the current report.
- Supply current costs from the same window. Use null or omit unknown fields. Money needs an amount and currency. Include two or three distinct alternatives with details, including the remove action.

Previous and current assessments are reconstructions from supplied evidence. Decisions, costs, alternatives and review evidence describe the current report. Corrections cannot erase supplied decisions. Preserve original records separately. This tool does no issuance, delivery, enrollment, persistence, scheduling or runtime control. No result establishes exit or authorizes resumption.
