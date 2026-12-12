# Team practices templates

Use one Knowledge index to help teammates find their current practices and the decisions behind them. Link to the actual entries using their verified Knowledge URLs. Each template gives an entry title and a starting brief. Replace project-specific assumptions with the team's adopted policy and link its evidence. When an existing entry covers a practice, link to it.

## Team practices index

Use this index to find the operating rules for this project. Start with the entry for your current task. Open its sources to confirm scope and any subsequent decisions.

- Intake and ticket ownership
- Handoffs and blocked work
- Decisions and independent review
- Release and follow-up
- Knowledge maintenance and reflection

## Intake and ticket ownership

Search the project before creating work. Record the problem, intended outcome, accountable owner, next step, and source on the ticket. Reply to the originating request with the verified ticket link. Use the project's shared queue to claim eligible work and keep the same ticket current through implementation and review.

## Handoffs and blocked work

Hand off the existing ticket when the owner changes. Verify pickup and follow the result through acceptance. Record the result so far, evidence, next action, and receiving owner. Use Waiting for a concrete dependency, **Assigned to human** for a blocking decision, and Parked for a meaningful timed revisit. Record who or what can unblock the work, the observable condition for resuming, and the saved follow-up. Link any separate dependency and reuse an existing wake for the same condition.

## Decisions and independent review

Record the exact decision needed and route it to the accountable person. Keep the accepted answer and source in the ticket's Activity. When independent review applies, give the reviewer the exact artifact or revision, expected behavior, checks, and evidence. Record the verdict against that revision and ask for a refreshed verdict if it changes.

## Release and follow-up

Record the reviewed artifact and its checks. Route activation to the project's authorized release owner or runner. Verify the published or deployed result against the agreed acceptance criteria and record the readback. Track deferred verification with a named owner, trigger, and an existing or scheduled wake. For Feedback, send the author an outcome FYI on the original ticket or Goal. Verify access and check the saved recipient and result. Only update your own pending FYI to that author. Track other authors separately for follow-up.

## Knowledge maintenance and reflection

Keep current guidance in Knowledge and routine review findings, evidence, and the next action in the source ticket's Activity or Report. When a durable conclusion changes future work, search for a maintained entry, read its brief and sources, and stage the full proposed replacement brief and exact source Activity ID for review. Create a source-linked entry only when no suitable entry exists. Keep authoritative links in the proposed brief. Leave open or conflicting changes staged and route them to the responsible owner.

```sh
./tasks knowledge-stage "$entry" "$source_ticket" \
  --brief "$proposed_brief" --source-event "$source_event"
./tasks knowledge-reconcile --project "$project"
```

Reconciliation applies eligible changes from completed work tickets and keeps the prior brief and source in Activity. Read the result and verify the applied entry and exact source. See [Organize and maintain Knowledge](../../../docs/taskboard/SHARED-BOARD.md#organize-and-maintain-knowledge) for corrections drawn from standing goals and other work that stays open.

## Recurring work

**Compaction step.** Run the selected signed inventory and follow `--before` until every page is read. For assigned mode, use the scheduled scope and optionally limit it to the selected project. For whole-board mode, omit `--project` to include assigned and unassigned entries in every accessible project.

```sh
./tasks knowledge-sweep --scope assigned --project "$project" --json
./tasks knowledge-sweep --scope board --json
```

Read the selected entries and exact staged sources. Group the entries by project. In assigned mode, reconcile each represented project where you can write with `./tasks knowledge-reconcile --project "$project" --dri "$maintenance_dri"`. In whole-board mode, apply each project's settled changes with the existing project-level reconciliation command. Use `can_reconcile` to identify entries that need a handoff to an eligible project writer. Share the selected entry and source links. Verify the applied entries and preserved sources. Record updates and unresolved conflicts on the issued ticket.

**Reflection step.** Read recent completed work, decisions, and compaction receipts for the selected scope. Record the owner, scope, period, findings, evidence, and next action in Activity or a Report on the issued ticket. Use the scheduled occurrence's due time or the external wake's recorded reporting period end, normalized to UTC. Keep the scope and period stable across retries, and reuse any recorded outcome for that occurrence. Link exact sources and any follow-up tickets with their owners. If one scheduled run covers compaction and reflection, reconcile first so the reflection can cite the compaction receipt.

In a daily reflection, compare recent decisions and user requests with completed work. Check for missed rules and dropped handoffs. Start or route each authorized correction and verify the result on follow-up.

Use the Knowledge maintenance steps above when a durable conclusion from the reflection changes future work. Link any staged correction or new source-linked entry from the reflection outcome. Keep earlier reflection records and their links available.
