"""Aggregate a bounded set of natural sender polls in one worker thread."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json
import sys
from time import monotonic_ns, thread_time_ns


_MAX_POLLS = 6
_MAX_NS = 90_000_000_000
_sample = ContextVar("sender_poll_sample", default=None)


def _accumulate(target, stage, calls, elapsed_ns, cpu_ns):
    totals = target.setdefault(stage, {"calls": 0, "elapsed_ns": 0})
    totals["calls"] += calls
    totals["elapsed_ns"] += elapsed_ns
    if cpu_ns is not None:
        totals["thread_cpu_ns"] = totals.get("thread_cpu_ns", 0) + cpu_ns


def timed(stage, *, cpu=True):
    def decorate(operation):
        @wraps(operation)
        def measured(*args, **kwargs):
            active = _sample.get()
            if active is None:
                return operation(*args, **kwargs)
            deadline, sample = active
            elapsed_start = monotonic_ns()
            if elapsed_start >= deadline:
                return operation(*args, **kwargs)
            cpu_start = thread_time_ns() if cpu else None
            try:
                return operation(*args, **kwargs)
            finally:
                _accumulate(
                    sample, stage, 1, monotonic_ns() - elapsed_start,
                    None if cpu_start is None else thread_time_ns() - cpu_start,
                )

        return measured

    return decorate


class PollTiming:
    def __init__(self):
        self.deadline = None
        self.polls = 0
        self.first_poll = {}
        self.steady_polls = {}
        self.finished = False

    @contextmanager
    def poll(self):
        start = monotonic_ns()
        if self.deadline is None:
            self.deadline = start + _MAX_NS
        if self.finished or start >= self.deadline:
            self.finish()
            yield
            return

        sample = {}
        token = _sample.set((self.deadline, sample))
        cpu_start = thread_time_ns()
        try:
            yield
        finally:
            elapsed_end = monotonic_ns()
            cpu_elapsed = thread_time_ns() - cpu_start
            _sample.reset(token)
            if elapsed_end <= self.deadline:
                self.polls += 1
                _accumulate(sample, "poll", 1, elapsed_end - start, cpu_elapsed)
                aggregate = self.first_poll if self.polls == 1 else self.steady_polls
                for stage, values in sample.items():
                    _accumulate(
                        aggregate, stage, values["calls"], values["elapsed_ns"],
                        values.get("thread_cpu_ns"),
                    )
            if self.polls == _MAX_POLLS or elapsed_end >= self.deadline:
                self.finish()

    def finish(self):
        if self.finished:
            return
        self.finished = True
        # One bounded record on the existing service stderr stream.
        try:
            print(json.dumps({
                "diagnostic": "sender_poll_timing", "polls": self.polls,
                "first_poll": self.first_poll, "steady_polls": self.steady_polls,
            }), file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
