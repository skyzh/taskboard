"""Exercise Jira changelog metadata without a Jira connection."""

import unittest

from tasks_jira_changelog import changelog_events


CREATED = "2030-02-15T09:59:00.000+0000"
LINK = {"field": "Link", "fieldtype": "jira", "from": None, "to": "10102", "toString": "Blocks FIX-2"}
CUSTOM = {"field": "Escalation", "fieldtype": "custom", "fieldId": "customfield_10014",
          "fromString": "None", "toString": "Sent"}


def history(*items, identifier="901"):
    return {"id": identifier, "created": CREATED, "items": list(items)}


class JiraChangelogTest(unittest.TestCase):
    def test_builtin_link_does_not_require_or_invent_a_field_id(self):
        for item in (LINK, {**LINK, "fieldId": ""}, {**LINK, "fieldId": None}):
            with self.subTest(item=item):
                event, = changelog_events("10101", [history(item, CUSTOM)], max_events=1)
                self.assertEqual((event.event_id, event.created), ("issue:10101:history:901", CREATED))
                self.assertEqual(event.changes, (LINK, CUSTOM))

    def test_explicit_field_id_is_preserved_without_affecting_event_identity(self):
        explicit = {**LINK, "fieldId": "issuelinks"}
        bare, = changelog_events("10101", [history(LINK)], max_events=1)
        updated, = changelog_events("10101", [history(explicit)], max_events=1)
        other, = changelog_events("10103", [history(LINK)], max_events=1)
        self.assertEqual(updated.changes, (explicit,))
        self.assertEqual(updated.event_id, bare.event_id)
        self.assertNotEqual(other.event_id, bare.event_id)

    def test_unknown_missing_fields_and_malformed_ids_fail_closed(self):
        for item in (
            {"field": "Unknown", "fieldtype": "jira"},
            {"field": "Link", "fieldtype": "custom"},
            {**LINK, "fieldId": 101},
        ):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, "field ID"):
                changelog_events("10101", [history(LINK), history(item, identifier="902")], max_events=2)

    def test_event_limit_applies_before_a_page_can_be_consumed(self):
        with self.assertRaisesRegex(ValueError, "event limit"):
            changelog_events("10101", [history(LINK), history(CUSTOM, identifier="902")], max_events=1)
        self.assertEqual(changelog_events("10101", [], max_events=1), ())
        with self.assertRaisesRegex(ValueError, "changelog ID"):
            changelog_events("10101", [history(LINK, identifier="not-an-id")], max_events=1)
