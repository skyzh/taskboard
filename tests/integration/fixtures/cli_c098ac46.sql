PRAGMA foreign_keys=OFF;
BEGIN TRANSACTION;
CREATE TABLE board_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
INSERT INTO board_settings VALUES('revision','1');
CREATE TABLE tasks (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL,
        dri TEXT NOT NULL,
        brief TEXT NOT NULL,
        priority TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('high', 'normal', 'low')),
        eta TEXT,
        record_kind TEXT NOT NULL DEFAULT 'work' CHECK (record_kind IN ('work', 'knowledge'))
    , project_prefix TEXT NOT NULL DEFAULT 'T', project_number INTEGER);
INSERT INTO tasks VALUES(1,'Original','Avery','','normal',NULL,'work','T',NULL);
CREATE TABLE events (
        id INTEGER PRIMARY KEY,
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        action TEXT NOT NULL,
        actor TEXT NOT NULL,
        at TEXT NOT NULL,
        state TEXT NOT NULL,
        note TEXT NOT NULL,
        waiting_on TEXT,
        links TEXT NOT NULL,
        context TEXT NOT NULL DEFAULT '{}'
    , backfill BOOLEAN NOT NULL DEFAULT FALSE, occurred_at TEXT, backfill_source TEXT, backfill_key TEXT);
INSERT INTO events VALUES(1,1,'add','Avery','2026-12-27T09:58:02Z','ready','Read',NULL,'[]','{}',0,NULL,NULL,NULL);
CREATE TABLE activity_deletions (
        event_id BIGINT PRIMARY KEY REFERENCES events (id),
        actor TEXT NOT NULL,
        at TEXT NOT NULL
    );
CREATE TABLE sources (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        source_key TEXT NOT NULL,
        target TEXT NOT NULL,
        digest TEXT,
        UNIQUE (kind, source_key)
    );
CREATE TABLE task_sources (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        source_id INTEGER NOT NULL REFERENCES sources (id),
        PRIMARY KEY (task_id, source_id)
    );
CREATE TABLE source_deliveries (
        source_id INTEGER NOT NULL REFERENCES sources (id),
        delivery_key TEXT NOT NULL,
        PRIMARY KEY (source_id, delivery_key)
    );
CREATE TABLE worker_runs (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks (id),
    worker TEXT NOT NULL,
    role TEXT NOT NULL,
    brief TEXT NOT NULL,
    effort TEXT NOT NULL,
    status TEXT NOT NULL,
    handle TEXT,
    result TEXT,
    report TEXT,
    disposition TEXT,
    planned_model TEXT,
    planned_runtime TEXT,
    model TEXT,
    runtime TEXT,
    session_id TEXT,
    session_url TEXT,
    assigned_at TEXT NOT NULL,
    started_at TEXT,
    reported_at TEXT,
    finalized_at TEXT
);
CREATE TABLE recurring_definitions (
        id INTEGER PRIMARY KEY,
        owner TEXT NOT NULL,
        schedule_key TEXT NOT NULL,
        title TEXT NOT NULL,
        step TEXT NOT NULL,
        cadence_hours INTEGER NOT NULL CHECK (cadence_hours > 0),
        first_at TEXT NOT NULL,
        next_at TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('active', 'paused', 'canceled')), project_prefix TEXT REFERENCES projects (prefix),
        UNIQUE (owner, schedule_key)
    );
CREATE TABLE recurring_occurrences (
        definition_id INTEGER NOT NULL REFERENCES recurring_definitions (id),
        due_at TEXT NOT NULL,
        deadline_at TEXT NOT NULL,
        task_id INTEGER UNIQUE REFERENCES tasks (id),
        issued_at TEXT,
        PRIMARY KEY (definition_id, due_at),
        CHECK ((task_id IS NULL) = (issued_at IS NULL))
    );
CREATE TABLE peer_asks (
        task_id INTEGER PRIMARY KEY REFERENCES tasks (id),
        source_task_id INTEGER NOT NULL REFERENCES tasks (id),
        requester TEXT NOT NULL,
        recipient TEXT NOT NULL,
        review_run_id INTEGER UNIQUE REFERENCES worker_runs (id),
        source_wait_event_id INTEGER REFERENCES events (id),
        result_event_id INTEGER REFERENCES events (id)
    );
CREATE TABLE assignee_watches (
        watcher TEXT NOT NULL,
        owner TEXT NOT NULL,
        PRIMARY KEY (watcher, owner)
    );
CREATE TABLE task_watches (
    task_id INTEGER NOT NULL REFERENCES tasks (id),
    watcher TEXT NOT NULL,
    after_event INTEGER NOT NULL,
    watch_mode TEXT NOT NULL DEFAULT 'summary_and_inbox' CHECK (watch_mode IN ('summary_only', 'summary_and_inbox')),
    inbox_after_event INTEGER,
    summary_enabled INTEGER NOT NULL DEFAULT 1 CHECK (summary_enabled IN (0, 1)),
    PRIMARY KEY (task_id, watcher)
);
CREATE TABLE task_references (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        url TEXT NOT NULL,
        label TEXT NOT NULL,
        icon TEXT,
        PRIMARY KEY (task_id, url)
    );
CREATE TABLE task_link_exclusions (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        kind TEXT NOT NULL,
        target TEXT NOT NULL,
        PRIMARY KEY (task_id, kind, target)
    );
CREATE TABLE goal_watches (
    task_id INTEGER NOT NULL REFERENCES tasks (id),
    watcher TEXT NOT NULL,
    after_event INTEGER NOT NULL,
    watch_mode TEXT NOT NULL DEFAULT 'summary_and_inbox' CHECK (watch_mode IN ('summary_only', 'summary_and_inbox')),
    inbox_after_event INTEGER,
    summary_enabled INTEGER NOT NULL DEFAULT 1 CHECK (summary_enabled IN (0, 1)),
    PRIMARY KEY (task_id, watcher)
);
CREATE TABLE milestones (
        task_id INTEGER PRIMARY KEY REFERENCES tasks (id),
        workstream TEXT NOT NULL,
        prerequisites TEXT NOT NULL
    );
CREATE TABLE task_tags (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        tag TEXT NOT NULL,
        PRIMARY KEY (task_id, tag)
    );
CREATE TABLE tasknote_snapshots (
        task_id INTEGER PRIMARY KEY REFERENCES tasks (id),
        digest TEXT NOT NULL
    );
CREATE TABLE task_steps (task_id INTEGER NOT NULL REFERENCES tasks (id), position INTEGER NOT NULL, label TEXT NOT NULL, checked INTEGER NOT NULL DEFAULT 0, started_at TEXT, started_by TEXT, completed_at TEXT, completed_by TEXT, outcome TEXT CHECK (outcome IS NULL OR (checked = 0 AND outcome IN ('skipped', 'canceled'))), resolved_at TEXT, resolved_by TEXT, removed INTEGER NOT NULL DEFAULT 0 CHECK (removed IN (0, 1)), PRIMARY KEY (task_id, position));
CREATE TABLE projects (
            prefix TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            dri TEXT
        );
INSERT INTO projects VALUES('T','Taskboard',NULL);
CREATE TABLE project_owner_grants (
        project TEXT NOT NULL REFERENCES projects (prefix),
        principal TEXT NOT NULL,
        PRIMARY KEY (project, principal)
    );
CREATE TABLE project_ring1 (
        project TEXT PRIMARY KEY REFERENCES projects (prefix),
        revision BIGINT NOT NULL DEFAULT 0
    );
CREATE TABLE project_ring1_members (
        project TEXT NOT NULL REFERENCES project_ring1 (project),
        principal TEXT NOT NULL,
        PRIMARY KEY (project, principal)
    );
CREATE TABLE project_dri_removals (
        project TEXT NOT NULL REFERENCES projects (prefix),
        principal TEXT NOT NULL,
        preview TEXT NOT NULL,
        receipt TEXT NOT NULL,
        PRIMARY KEY (project, principal)
    );
CREATE TABLE task_project_aliases (
        project_prefix TEXT NOT NULL REFERENCES projects (prefix),
        project_number INTEGER NOT NULL,
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        PRIMARY KEY (project_prefix, project_number)
    );
CREATE TABLE recurring_review_tickets (
        definition_id BIGINT PRIMARY KEY REFERENCES recurring_definitions (id) NOT NULL,
        task_id BIGINT UNIQUE REFERENCES tasks (id)
    );
CREATE TABLE recurring_review_runs (
        definition_id BIGINT NOT NULL REFERENCES recurring_review_tickets (definition_id),
        due_at TEXT NOT NULL,
        ready_event_id BIGINT NOT NULL UNIQUE REFERENCES events (id),
        completed_event_id BIGINT UNIQUE REFERENCES events (id),
        PRIMARY KEY (definition_id, due_at),
        FOREIGN KEY (definition_id, due_at) REFERENCES recurring_occurrences (definition_id, due_at)
    );
CREATE TABLE recurring_review_retirements (
        definition_id BIGINT PRIMARY KEY REFERENCES recurring_definitions (id) NOT NULL,
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        event_id BIGINT NOT NULL UNIQUE REFERENCES events (id),
        due_at TEXT,
        FOREIGN KEY (definition_id, due_at) REFERENCES recurring_occurrences (definition_id, due_at)
    );
CREATE TABLE project_maintenance (
        project TEXT PRIMARY KEY REFERENCES projects (prefix),
        definition_id INTEGER NOT NULL UNIQUE REFERENCES recurring_definitions (id),
        members TEXT NOT NULL DEFAULT '[]'
    );
CREATE TABLE release_batches (
        id INTEGER PRIMARY KEY,
        release_id TEXT NOT NULL UNIQUE,
        candidate TEXT NOT NULL,
        release_number INTEGER UNIQUE
    );
CREATE TABLE release_events (
        batch_id INTEGER NOT NULL REFERENCES release_batches (id),
        status TEXT NOT NULL,
        active TEXT,
        at TEXT NOT NULL,
        receipt_url TEXT,
        activity_task_id INTEGER REFERENCES tasks (id),
        PRIMARY KEY (batch_id, status)
    );
CREATE TABLE release_tasks (
        batch_id INTEGER NOT NULL REFERENCES release_batches (id),
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        PRIMARY KEY (batch_id, task_id)
    );
CREATE TABLE release_changelogs (
        batch_id INTEGER PRIMARY KEY REFERENCES release_batches (id),
        data TEXT NOT NULL
    );
CREATE TABLE merge_candidates (
        submission_event_id INTEGER PRIMARY KEY REFERENCES events (id),
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        candidate TEXT NOT NULL,
        target TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'submitted',
        review_event_id INTEGER REFERENCES events (id),
        status_event_id INTEGER NOT NULL REFERENCES events (id),
        squash TEXT,
        UNIQUE (task_id, candidate, target)
    );
CREATE TRIGGER reserve_task_project_alias
    AFTER INSERT ON tasks
    WHEN EXISTS (
        SELECT 1 FROM task_project_aliases
        WHERE project_prefix = NEW.project_prefix AND project_number = NEW.project_number
    )
    BEGIN
        UPDATE tasks SET project_number = (
            SELECT MAX(project_number) + 1 FROM task_project_aliases
            WHERE project_prefix = NEW.project_prefix
        ) WHERE id = NEW.id;
    END;
CREATE UNIQUE INDEX events_backfill_key
        ON events (task_id, actor, backfill_key) WHERE backfill
    ;
CREATE INDEX events_task_worker_start ON events (task_id, id) WHERE CASE WHEN action = 'log' THEN json_extract(context, '$.audit.action') = 'worker-start' ELSE FALSE END;
CREATE UNIQUE INDEX task_project_number ON tasks (project_prefix, project_number);
CREATE INDEX recurring_review_retirements_task
       ON recurring_review_retirements (task_id, event_id DESC);
CREATE INDEX release_tasks_by_task ON release_tasks (task_id, batch_id);
CREATE INDEX merge_candidates_latest ON merge_candidates (task_id, submission_event_id DESC);
COMMIT;
