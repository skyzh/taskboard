"""Exercise watcher criteria and trusted provider events with local data."""

import json
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from taskboard_server import watcher_identity
import tasks_extensions
from tasks_extensions import configuration
import tasks_source_adapters
from tasks_source_adapters import normalize, provider_event


PULL = "https://github.com/example/board/pull/10"
SHA = "1" * 40
COMMIT = "https://github.com/example/board/commit/" + SHA
CHECKS = [{"name": "Build", "app_id": 19}]
RULES = configuration(json.dumps({"T": {
    "github-events": {"repository": "Example/Board",
                      "activity": {"review-approved": {}, "review-changes-requested": {}},
                      "ci_jobs": {"tracked_checks": CHECKS}},
}}))["T"]


class SourceAdapterTest(unittest.TestCase):
    def test_github_criteria_pin_only_configured_checks(self):
        self.assertEqual(normalize(PULL.replace("board", "Board") + "/", {"event": "merged"}, RULES), {
            "provider": "github", "extension": "github-events", "event": "merged", "url": PULL,
        })
        for state in ({}, {"state": "approved"}, {"state": "changes_requested"}):
            self.assertEqual(normalize(PULL, {"event": "review", **state}, RULES).get("state"), state.get("state"))
        ci = normalize(PULL, {"event": "ci-result", "head_sha": SHA}, RULES)
        self.assertEqual((ci["head_sha"], ci["required_checks"]), (SHA, CHECKS))
        for url in (PULL, COMMIT):
            for event in ("eligible", "deployed"):
                self.assertEqual(normalize(url, {"event": event}, RULES)["url"], url)

    def test_unknown_targets_and_criteria(self):
        for url, criteria in (
            (PULL.replace("example", "other"), {"event": "merged"}), (PULL, {"event": "merged", "extra": True}),
            (PULL, {"event": "review", "state": "commented"}), (PULL, {"event": "ci-result", "head_sha": "abc"}),
            (PULL, {"event": "ci-result", "head_sha": SHA, "required_checks": []}), (COMMIT, {"event": "merged"}),
        ):
            with self.subTest(url=url, criteria=criteria), self.assertRaises(ValueError):
                normalize(url, criteria, RULES)
        with self.assertRaises(ValueError):
            normalize(PULL, {"event": "merged"}, {})
        disabled = configuration('{"T":{"github-events":{"repository":"example/board","merge":false}}}')["T"]
        for criteria in ({"event": "merged"}, {"event": "review"}, {"event": "ci-result", "head_sha": SHA}):
            with self.assertRaises(ValueError):
                normalize(PULL, criteria, disabled)


ORIGIN = "https://builds.example.test"
BUILD = ORIGIN + "/runs/42"
CRITERIA = {"event": "finished", "result": "passed"}


def validate(url, criteria):
    target = urlsplit(url)
    if (target.path != "/runs/42" or target.query or target.fragment
            or criteria.keys() != {"event", "result"} or criteria["event"] != "finished"
            or criteria["result"] not in ("passed", "failed")):
        raise ValueError("Choose a build and a final result.")


def decode(payload):
    if not isinstance(payload, dict) or payload.get("kind") != "run.finished":
        raise ValueError("Expected a finished run.")
    return {"url": payload.get("link"), "criteria": {"event": "finished", "result": payload.get("outcome")},
            "event_id": payload.get("id"), "at": payload.get("time")}


class DownstreamWatcherTest(unittest.TestCase):
    def setUp(self):
        for registry in (tasks_extensions.REGISTRY, watcher_identity.NAMES, tasks_source_adapters.ADAPTERS):
            restore = patch.dict(registry)
            restore.start()
            self.addCleanup(restore.stop)
        tasks_extensions.register_source_watcher("builds", "Builds", validate, decode)
        self.rules = configuration(json.dumps({"T": {"builds-events": {"origin": ORIGIN}}}))["T"]

    def test_allowlisted_origins_and_watcher_names(self):
        for origin in ("http://test", "https://user@test", "https://test/path", "https://test?q",
                       "https://test#x", "https://test:65536", "https://test\n", None):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                configuration(json.dumps({"T": {"builds-events": {"origin": origin}}}))
        rules = {**RULES, **self.rules}
        self.assertEqual(set(watcher_identity.configured("T", {"T": rules}).values()), set(rules))
        self.assertEqual(watcher_identity.NAMES["builds-events"], "Builds")

    def test_registration_scopes_custom_criteria_to_the_configured_origin(self):
        watch = normalize(BUILD, CRITERIA, self.rules)
        self.assertEqual(watch["event"], "finished")
        for url, criteria in (
            (BUILD.replace(".test", ".test.other"), CRITERIA), (BUILD + "?q=test", CRITERIA),
            (BUILD, {"event": "started"}), (BUILD, {**CRITERIA, "result": []}),
            (BUILD, {**CRITERIA, "extra": True}),
        ):
            with self.subTest(url=url, criteria=criteria), self.assertRaises(ValueError):
                normalize(url, criteria, self.rules)
        with self.assertRaises(ValueError):
            normalize(BUILD, CRITERIA, {})

    def test_decoded_event_preserves_custom_criteria_and_normalizes_time(self):
        payload = {"kind": "run.finished", "link": BUILD, "outcome": "passed",
                   "id": "build-42", "time": "2030-01-02T10:00:00+01:00"}
        result = provider_event("builds", payload, self.rules)
        self.assertEqual(result["criteria"], CRITERIA)
        self.assertEqual((result["url"], result["event"]), (BUILD, "finished"))
        self.assertEqual((result["event_id"], result["at"]), ("build-42", "2030-01-02T09:00:00Z"))
        for changes in ({"kind": "run.started"}, {"outcome": "waiting"}, {"time": "2030-01-02"},
                        {"id": ""}, {"link": BUILD.replace(".test", ".test.other")}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                provider_event("builds", {**payload, **changes}, self.rules)
        with self.assertRaises(ValueError):
            provider_event("builds", payload, {})

    def test_unregistered_and_duplicate_watchers_are_rejected(self):
        with self.assertRaises(ValueError):
            configuration(json.dumps({"T": {"unknown-events": {"origin": ORIGIN}}}))
        for name in ("github", "builds"):
            with self.assertRaises(ValueError):
                tasks_extensions.register_source_watcher(name, "Other", validate, decode)
