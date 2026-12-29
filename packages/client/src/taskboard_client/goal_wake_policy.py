"""Goal and ask reminder policy shared by watcher files and hosted services.

The storage adapter must hold its writer for the entire transaction. An
unconfirmed carrier launch keeps its reservation until proven unstarted.
"""

OCCURRENCE_KINDS = {"explore", "review"}


def _candidate(row, day, episode):
    offer = {
        "task": row["ticket"], "goal_day": day, "goal_kind": row["kind"],
        "goal_key": row["key"], "completed_checks": row["completed_checks"],
    }
    if row["kind"].startswith("standing-"):
        offer["goal_episode"] = episode
    return offer


class GoalWakePolicy:
    def observe_working(self):
        self.working_seen = True

    def ask_available(self, cue_key):
        with self.transaction() as db:
            return self._cue(db, "ask:" + cue_key) is None

    def reserve_ask(self, offer):
        with self.transaction() as db:
            return self._insert(db, "ask:" + offer["cue_key"], "ask:" + offer["ticket"],
                                offer["remind_on"], 0, "unknown")

    def release_unstarted_ask(self, cue_key):
        with self.transaction() as db:
            self._release(db, "ask:" + cue_key)

    def record_ask_wake(self, cue_key, reminder):
        with self.transaction() as db:
            self._record(db, "ask:" + cue_key, reminder)

    def select(self, snapshot):
        if snapshot["ordinary_busy"]:
            self.observe_busy()
            return None
        standing = snapshot["standing"]
        continuation = standing.get("continuation_event") if standing else None
        exploring_turn = self.working_seen and standing and standing.get("keep_exploring")
        day = snapshot["day"]
        drain_event = snapshot["drain_event"]
        with self.transaction() as db:
            if "occurrences" in snapshot:
                return self.select_occurrence(db, snapshot, day)
            busy, episode, previous = self._handoff(db)
            if not episode or busy or exploring_turn or drain_event > previous:
                episode += 1
                self._advance(db, episode, max(drain_event, previous))
            if exploring_turn:
                self.working_seen = False
            for row in snapshot["cues"]:
                offer = _candidate(row, day, episode)
                if self.available(db, offer):
                    return offer
            if not standing or (snapshot["busy"] and continuation is None):
                return None
            ticket = standing["ticket"]
            kind, key = ("standing-drain", f"drain:{ticket}:{episode}")
            if continuation is not None:
                kind, key = ("standing-continuation", f"continue:{ticket}:{continuation}")
            offer = _candidate({**standing, "kind": kind, "key": key}, day, episode)
            return offer if self.available(db, offer) else None

    def select_occurrence(self, db, snapshot, day):
        occurrences = snapshot["occurrences"]
        reviews = [row for row in occurrences if row["kind"] == "review"]
        scheduled = {row["ticket"] for row in reviews}
        # An exact scheduled Review takes the place of the legacy daily cue.
        # A deadline without one and existing exact-time paths still have a carrier.
        fallback = [row for row in snapshot["cues"] if row["kind"] == "timed"
                    or (row["kind"] == "deadline" and row["ticket"] not in scheduled)]
        explore = [row for row in occurrences if row["kind"] == "explore"]
        for row in (*reviews, *fallback, *explore):
            offer = _candidate(row, day, episode=None)
            if self.available(db, offer):
                return offer
        return None

    def available(self, db, offer):
        if self._cue(db, offer["goal_key"]):
            return False
        if offer["goal_kind"] == "standing-continuation":
            return self._cue(db, _drain(offer)) is None
        if offer["goal_kind"] in OCCURRENCE_KINDS or offer["goal_kind"] == "timed":
            return True
        previous = self._previous(db, offer["task"], offer["goal_day"])
        if previous is None:
            return True
        return offer["goal_kind"] == "standing-drain" and offer["completed_checks"] > previous

    def reserve(self, offer):
        """Claim the one send before contacting the carrier. An interruption stays unknown."""
        with self.transaction() as db:
            if not self.available(db, offer):
                return False
            values = offer["task"], offer["goal_day"], offer["completed_checks"]
            if not self._insert(db, offer["goal_key"], *values, "unknown"):
                return False
            if offer["goal_kind"] in ("standing-daily", "standing-continuation"):
                self._insert(db, _drain(offer), *values, "coalesced")
        return True

    def release_unstarted(self, offer):
        with self.transaction() as db:
            removed = self._release(db, offer["goal_key"])
            if removed and offer["goal_kind"] in ("standing-daily", "standing-continuation"):
                self._release_drain(db, _drain(offer), offer["goal_day"])

    def requested(self, offer, reminder):
        with self.transaction() as db:
            self._record(db, offer["goal_key"], reminder)

    def reminder(self, offer):
        with self.transaction() as db:
            return self._cue(db, offer["goal_key"])[0]


def _drain(offer):
    return f"drain:{offer['task']}:{offer['goal_episode']}"
