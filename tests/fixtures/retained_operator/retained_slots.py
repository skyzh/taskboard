"""Single-generation development operator. Keep the prior slot running."""
from pathlib import Path
import json

import retained_launch as guard
from release_plan import ReleaseRejected, write_json
from release_slots import ReleaseSlots, _SLOT_PROBE_ATTEMPTS


class RetainedSlots(ReleaseSlots):
    def binding(self, release=None):
        record = guard.read(release, self.ledger)
        guard.require(self.development_fix_forward and self.grant is None
                      and set(self.units) == {4397, guard.PORT}
                      and self.units[guard.PORT] == record["unit"]
                      and self.selector == Path(record["selector"]))
        return record

    def bind_journal(self, marker):
        record = self.binding()
        guard.require(marker["candidate"] == record["manifest"] and marker["base"] == guard.PRIOR
                      and marker["previous"] == guard.PRIOR and marker["slots"] == [4397, guard.PORT]
                      and marker.get("development_fix_forward") is True)
        return guard.pin(record)

    def prepare(self, port, release, previous):
        record = self.binding(release)
        guard.require(self.selected() == 4397 and previous.name == guard.PRIOR and port == guard.PORT
                      and not guard.state("selected").exists() and not guard.state("pending").exists())
        self.verify(4397, previous)
        write_json(guard.state("pending"), guard.pin(record))
        super().prepare(port, release, previous)

    def _launch(self, *args, **kwargs):
        raise AssertionError("No unit launch in the synthetic fixture")

    def verify(self, port, release, *, attempts=_SLOT_PROBE_ATTEMPTS):
        if port == 4397:
            guard.require(release.name == guard.PRIOR and self.selected() == port)
            return super().verify(port, release, attempts=attempts)
        guard.require(port == guard.PORT)
        guard.checked_pin(self.binding(release))
        for attempt in range(attempts):
            try:
                before = guard.proof(self, release)
                super().verify(port, release, attempts=1)
                guard.require(before == guard.proof(self, release))
                return
            except (OSError, ReleaseRejected, RuntimeError):
                if attempt + 1 == attempts:
                    raise
                self.pause(1)

    def promote(self):
        record = self.binding()
        guard.require(self.selected() == guard.PORT)
        guard.checked_pin(record)
        guard.require(self._release_file(guard.PORT).read_text() == record["manifest"] + "\n")
        self.verify(guard.PORT, Path(record["release"]))
        if guard.state("pending").exists():
            guard.state("pending").replace(guard.state("selected"))

    def select(self, port):
        record = self.binding()
        guard.require(port == guard.PORT and self.selected() == 4397)
        guard.require(self._release_file(port).read_text() == record["manifest"] + "\n")
        self.verify(port, Path(record["release"]))
        super().select(port)
        self.promote()

    def reconcile(self, marker, active):
        guard.require(marker.get("retained") == self.bind_journal(marker))
        if self.selected() == guard.PORT:
            self.promote()
            return
        guard.require(active.name == guard.PRIOR and not guard.state("selected").exists())
        self.verify(4397, active)
        pending = guard.state("pending")
        if pending.exists():
            guard.require(json.loads(pending.read_bytes()) == marker["retained"])
            self.stop_unselected_candidate(guard.PORT, Path(self.binding()["release"]))
            pending.unlink()
