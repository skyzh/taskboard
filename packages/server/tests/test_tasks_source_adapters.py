"""Exercise watcher criteria and trusted provider events with local data."""

import json
import unittest

from taskboard_server import watcher_identity
from tasks_extensions import configuration
from tasks_source_adapters import normalize, provider_event


PULL = "https://github.com/example/board/pull/10"
SHA = "1" * 40
COMMIT = "https://github.com/example/board/commit/" + SHA
JIRA = "https://example.atlassian.net/browse/OPS-1"
INCIDENT = "https://example.pagerduty.com/incidents/P123"
CHECKS = [{"name": "Build", "app_id": 19}]
RULES = configuration(json.dumps({"T": {
    "github-events": {"repository": "Example/Board",
                      "activity": {"review-approved": {}, "review-changes-requested": {}},
                      "ci_jobs": {"tracked_checks": CHECKS}},
    "jira-events": {"origin": "https://example.atlassian.net"},
    "pagerduty-events": {"origin": "https://example.pagerduty.com"},
}}))["T"]


class SourceAdapterTest(unittest.TestCase):
    def test_allowlisted_origins_and_watcher_names(self):
        for origin in ("http://test", "https://user@test", "https://test/path", "https://test?q",
                       "https://test#x", "https://test:65536", "https://test\n", None):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                configuration(json.dumps({"T": {"jira-events": {"origin": origin}}}))
        self.assertEqual(set(watcher_identity.configured("T", {"T": RULES}).values()), set(RULES))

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
            (JIRA, {"event": "status", "status": ""}), (JIRA, {"event": "status", "status": []}),
            (JIRA + "?q=test", {"event": "status", "status": "Done"}), (JIRA, {"event": "resolved"}),
            (INCIDENT, {"event": "closed"}), (INCIDENT, {"event": "resolved", "state": "wrong"}),
            (INCIDENT.replace(".com", ".com.other"), {"event": "resolved"}),
        ):
            with self.subTest(url=url, criteria=criteria), self.assertRaises(ValueError):
                normalize(url, criteria, RULES)
        for url, event in ((JIRA, {"event": "status", "status": "Done"}), (INCIDENT, {"event": "resolved"}),
                           (PULL, {"event": "merged"})):
            with self.assertRaises(ValueError):
                normalize(url, event, {})
        disabled = configuration('{"T":{"github-events":{"repository":"example/board","merge":false}}}')["T"]
        for criteria in ({"event": "merged"}, {"event": "review"}, {"event": "ci-result", "head_sha": SHA}):
            with self.assertRaises(ValueError):
                normalize(PULL, criteria, disabled)

    def test_jira_uses_system_status_and_stable_history_identity(self):
        item = {"fieldtype": "jira", "fieldId": "status", "field": "status", "toString": "In Review"}
        issue = {"id": "42", "key": "OPS-1"}
        history = {"id": "7", "created": "2030-01-02T10:00:00+0100",
                   "items": [{"field": "Link", "fieldtype": "jira"}, item]}
        self.assertEqual(provider_event("jira", {"issue": issue, "changelog": history}, RULES), {
            **normalize(JIRA, {"event": "status", "status": "In Review"}, RULES),
            "event_id": "issue:42:history:7", "at": "2030-01-02T09:00:00Z",
        })
        for changes in ({"items": [{**item, "fieldtype": "custom"}]}, {"items": [item, item]},
                        {"created": "2030-01-02"}, {"id": "invalid"}):
            with self.assertRaises(ValueError):
                provider_event("jira", {"issue": issue, "changelog": {**history, **changes}}, RULES)
        with self.assertRaises(ValueError):
            provider_event("jira", {"issue": {**issue, "self": "https://other/issue/42"}, "changelog": history}, RULES)

    def test_pagerduty_event_type_and_url_must_agree_with_incident(self):
        for status in ("acknowledged", "resolved"):
            incident = {"id": "P123", "html_url": INCIDENT, "status": status}
            event = {"id": "event-1", "event_type": "incident." + status,
                     "occurred_at": "2030-01-02T09:00:00Z", "data": incident}
            self.assertEqual(provider_event("pagerduty", {"event": event}, RULES), {
                **normalize(INCIDENT, {"event": status}, RULES), "event_id": "event-1", "at": event["occurred_at"],
            })
            for changes in ({"id": "P456"}, {"html_url": INCIDENT + "/other"}, {"status": "triggered"}):
                with self.assertRaises(ValueError):
                    provider_event("pagerduty", {"event": {**event, "data": {**incident, **changes}}}, RULES)
