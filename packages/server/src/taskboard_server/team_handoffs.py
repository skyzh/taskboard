"""Project-ranked Goal cards, scoped requests and recent worker observations."""

import tasks_storage
from collections import Counter, defaultdict
from datetime import datetime, timedelta

import tasks_activity_deletions as deletions
import tasks_core as ledger
from taskboard_server import goal_work
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_runtime_observations as runtime

FRESH = timedelta(minutes=3)
RANKS = {f"team-rank-{rank}": rank for rank in range(1, 6)}


def working(board, project, now, enrollments, roster, current, args):
    # Use the same enrollment and project boundaries as Stats. A sample
    # proves activity, not which of several concurrent tickets it belongs to.
    samples = defaultdict(lambda: defaultdict(list))
    for prefix, agents in runtime._visible_enrollments(board.db, enrollments, roster, board.principal, project):
        owners = [a["ledger_key"] for a in agents]
        for sample in runtime.project_samples(board.db, prefix, owners, now - FRESH, now + runtime.MINUTE, now):
            owner = sample["owner"]
            if datetime.fromisoformat(sample["observed_at"]) < now - FRESH:
                continue
            samples[owner][sample["slot"]].append(sample)
    latest = {owner: list(runtime.merge_project_samples(slots))[-1] for owner, slots in samples.items()}
    latest = {owner: row for owner, row in latest.items()
              if row["raft_activity"] or row["state"] in ("working", "idle")}
    active = {owner for owner, row in latest.items()
              if row["raft_activity"] in ("working", "thinking") or row["state"] == "working"}
    people = profiles.visible_by_keys(board.db, active, board.base)
    work = defaultdict(list)
    if active:
        for row in board.db.execute(current + " AND events.state = 'in_progress'", args):
            if row["dri"] in active:
                work[row["dri"]].append(row)
    items = []
    for owner in sorted(active):
        single = work[owner][0] if len(work[owner]) == 1 else None
        items.append({"owner": owner, "owner_profile": people.get(owner), "observed_at": latest[owner]["observed_at"],
                      "ticket": projects.row_reference(single) if single else None,
                      "title": single["title"] if single else None})
    return {"status": "available" if latest else "unknown", "items": items}


def order(row, now):
    state = row["state"]
    return (state not in ("ready", "in_progress"), ledger.PRIORITIES.index(row["priority"]),
            not (row["eta"] and ledger.parse_eta(row["eta"]) < now), state != "in_progress",
            state == "parked", row["at"], row["event_id"])


def cards(board, current, args, now, waits, result, limit):
    # Never rank from the browser's loaded page or fall back to arbitrary
    # unranked tickets. Only an open Goal can supply a priority.
    marks = ",".join("?" for _ in RANKS)
    goals = board.db.execute(f"""
        WITH visible AS ({current})
        SELECT v.id, v.project_prefix, v.project_number, v.title, g.goal_id, tag.tag
        FROM task_tags AS tag JOIN visible AS v ON v.id = tag.task_id
        JOIN goal_outcomes AS g ON g.legacy_task_id = v.id AND g.project = v.project_prefix
        JOIN task_goals AS active ON active.task_id = v.id AND active.retired = 0
        WHERE tag.tag IN ({marks}) AND g.state = 'open' AND v.display_state NOT IN ('done', 'closed')
        ORDER BY tag.tag, v.project_prefix, v.id LIMIT ?
        """, (*args, *RANKS, limit + 1)).fetchall()
    if not goals:
        return []
    if len(goals) > limit:
        result["partial"] = True
    ranks = Counter(row["tag"] for row in goals)
    selected = {}
    for goal in goals[:limit]:
        if goal["goal_id"] in selected:
            result["partial"] = True
        else:
            selected[goal["goal_id"]] = goal

    links = defaultdict(list)
    rows = {}
    results = {}
    ids = ",".join("?" for _ in selected)
    for row in board.db.execute(f"""
        WITH visible AS ({current})
        SELECT v.*, link.goal_id, peer.review_run_id, peer.result_event_id,
               finished.id AS finished_id, finished.at AS finished_at,
               CASE WHEN finished.action = 'done' THEN finished.note END AS result_note,
               {tasks_storage.json_value('opening.context', 'manual_review.pull')} AS manual_review
        FROM {goal_work.source(board.db)} AS link
        JOIN visible AS v ON v.id = link.task_id
        LEFT JOIN events AS finished ON finished.id = CASE WHEN v.display_state = 'done'
            THEN {ledger.done_episode_start_sql('v.id', 'v.event_id')} END
        LEFT JOIN peer_asks AS peer ON peer.task_id = v.id
        LEFT JOIN events AS opening ON opening.id = (
            SELECT MIN(id) FROM events WHERE task_id = peer.task_id AND action = 'add')
        WHERE link.goal_id IN ({ids}) AND v.display_state <> 'closed'
        """, (*args, *selected)):
        if row["project_prefix"] != selected[row["goal_id"]]["project_prefix"]:
            continue
        key = projects.row_reference(row)
        if row["display_state"] == "done":
            previous = results.get(row["goal_id"])
            if row["finished_id"] and (not previous or (row["finished_at"], row["finished_id"]) >
                                       (previous["at"], previous["event_id"])):
                results[row["goal_id"]] = {"ticket": key, "title": row["title"],
                                           "event_id": row["finished_id"], "at": row["finished_at"]}
                if board.principal and row["result_note"]:
                    results[row["goal_id"]]["note"] = row["result_note"]
            continue
        links[row["goal_id"]].append(key)
        rows[key] = row

    # Follow only explicit, visible wait edges. Linked parents and children
    # are a single chain, even when the child wins the action ranking.
    parent = {}
    for key, edge in waits.items():
        if edge["kind"] in ("ticket", "checklist") and key in rows:
            child = edge["target"]["key"]
            if child in rows:
                parent.setdefault(child, key)
    decisions = {ask["ticket"] for ask in result["decisions"]}
    removed = deletions.deleted_ids(board.db, (item["event_id"] for item in results.values()))
    choices = []
    for goal_id, goal in selected.items():
        keys = links[goal_id]
        card = {"rank": RANKS[goal["tag"]], "tied": ranks[goal["tag"]] > 1,
                "goal_ticket": projects.row_reference(goal), "goal_title": goal["title"],
                "ticket": None, "title": None, "owner": None, "owner_profile": None, "stage": "unknown",
                "next_step": None, "event_id": None, "at": None, "stages": []}
        outcome = results.get(goal_id)
        if outcome and outcome["event_id"] not in removed:
            card["completed"] = outcome
        chain = []
        if keys:
            # A blocked ancestor cannot displace the linked peer who can
            # actually advance it, including when both are currently waiting.
            leaves = [k for k in keys if not any(parent.get(child) == k for child in keys)]
            key = min(leaves or keys, key=lambda k: order(rows[k], now))
            chain = [key]
            while parent.get(key) in keys and parent[key] not in chain and len(chain) < 3:
                key = parent[key]
                chain.insert(0, key)
        choices.append((card, chain))
    chosen = [rows[key] for _, chain in choices for key in chain]
    people = profiles.visible_by_keys(board.db, [row["dri"] for row in chosen if row["dri"]], board.base)
    deleted = deletions.deleted_ids(board.db, (row["event_id"] for row in chosen))
    latest = {}
    if chosen:
        marks = ",".join("?" for _ in chosen)
        latest = {e["task_id"]: e for e in board.db.execute(f"""
            SELECT tasks.id AS task_id, e.id, e.at FROM tasks JOIN events AS e ON e.id = (
                SELECT id FROM events WHERE task_id = tasks.id AND actor = tasks.dri
                AND action IN ('start','resume','update','log') AND NOT backfill
                AND {deletions.visible_sql(board.db)}
                ORDER BY id DESC LIMIT 1)
            WHERE tasks.id IN ({marks})""", tuple(row["id"] for row in chosen))}

    for card, chain in choices:
        for key in chain:
            row = rows[key]
            owner = row["dri"]
            stage = "waiting" if row["state"] == "human_review" else row["state"]
            if key != chain[-1]:
                stage = "requested"
            elif stage == "in_progress" and not row["result_event_id"] and (row["manual_review"] or row["review_run_id"]):
                stage = "review"
            event, at = row["event_id"], row["at"]
            evidence = latest.get(row["id"])
            live = False
            if stage in ("in_progress", "review") and evidence and evidence["id"] >= event:
                event, at = evidence["id"], evidence["at"]
                live = now - FRESH <= datetime.fromisoformat(at) <= now
            if event in deleted or (row["state"] == "human_review" and key not in decisions):
                event, at = None, None
            item = {"ticket": key, "owner": owner, "owner_profile": people.get(owner), "stage": stage,
                    "event_id": event, "at": at, "live": live}
            card["stages"].append(item)
            if key == chain[-1]:
                step = None
                if row["state"] == "human_review":
                    step = "Waiting on you" if key in decisions else "Waiting for a decision"
                elif row["event_id"] not in deleted:
                    step = ledger.current_summary(row)[1]
                card.update(item, title=row["title"], next_step=step, reopened=row["current_action"] == "reopen")
    return [card for card, _ in choices]
