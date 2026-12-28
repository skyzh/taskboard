import json
import subprocess
import sys
from pathlib import Path
import unittest

from tools.examples.experiment_report.report import DAY, report, reference_key


TRUSTED = ("https://example.test/tasks/", "https://board.test/tasks/", "https://board.test/Tasks/",
           "https://other.test/tasks/", "https://board.test:8443/tasks/")


def evaluate(data):
    return report(data, trusted_mounts=TRUSTED)


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path(__file__).with_name("example.json").read_text())
        self.rows = self.data["evidence"]
        self.first = dict(self.rows[2], bins=35, events=57)
        self.second = dict(self.rows[3], bins=35, events=57)

    def cpu(self):
        return report(self.data)["current"]["metrics"]["cpu"]

    def test_correction_retains_explicit_decision(self):
        result = report(self.data)
        old = result["previous"]["metrics"]
        new = result["current"]["metrics"]
        self.assertEqual(old["cold"]["trigger"], {"reason": "24 hours", "at": DAY})
        self.assertIsNone(new["cold"]["trigger"])
        self.assertEqual(new["cold"]["deadline"], DAY + 3600)
        self.assertEqual(new["cpu"], old["cpu"])
        self.assertEqual(result["decisions"], [self.rows[4]])
        self.assertEqual([r["result"] for r in new["cpu"]["attempts"]],
                         ["inconclusive", "inconclusive"])
        self.assertEqual(result["current"]["first_trigger_at"], DAY)
        self.rows[-1]["received"] = 4000
        self.assertIsNone(report(self.data)["previous"]["metrics"]["cold"]["trigger"])

    def test_two_flat_rounds_win_once(self):
        self.rows[:] = [self.second, self.first, self.first,
                        dict(self.first, id="copy", received=5000)]
        result = report(self.data)
        self.assertEqual(result["current"]["first_trigger_at"], self.second["at"])
        self.assertEqual(len(self.cpu()["attempts"]), 2)
        self.assertEqual(self.cpu()["trigger"]["reason"], "two unsuccessful rounds")
        self.assertFalse(result["decisions"])
        self.rows.reverse()
        self.assertEqual(report(self.data), result)

    def test_timing_at_boundary(self):
        for delay in (0, 1):
            for value in (3, 4):
                t = DAY + delay
                self.rows[:] = [self.first, dict(self.second, at=t, received=t, value=value)]
                self.assertEqual(self.cpu()["trigger"], {"reason": "24 hours", "at": DAY})
                self.assertEqual(self.cpu()["best"], 4)
        self.rows.clear()
        self.data.pop("previous_as_of")
        self.data["as_of"] = DAY - 1
        self.assertIsNone(self.cpu()["trigger"])

    def test_incomparable_cannot_reset_or_count(self):
        for change in (dict(matched=False), dict(live=False), dict(recipe="different"),
                       dict(bins=34), dict(events=56), dict(value=None), dict(value=False)):
            with self.subTest(change=change):
                self.rows[:] = [self.first, {**self.second, "value": 3, **change}]
                self.assertEqual(self.cpu()["attempts"][1]["result"], "inconclusive")
                self.assertEqual(self.cpu()["trigger"]["at"], DAY)
        self.data["metrics"]["cpu"]["baseline"] = None
        self.rows[:] = [self.first, self.second]
        self.assertIsNone(self.cpu()["best"])
        self.assertEqual(self.cpu()["trigger"]["at"], DAY)

    def test_improvement_resets_cpu_only(self):
        third = dict(self.second, id="third", round="third", at=3000, received=3000)
        self.rows[:] = [self.first, dict(self.second, value=3), third]
        metrics = report(self.data)["current"]["metrics"]
        self.assertEqual(metrics["cpu"]["deadline"], DAY + self.second["at"])
        self.assertEqual(metrics["cpu"]["attempts"][-1]["result"], "worse")
        self.assertIsNone(metrics["cpu"]["trigger"])
        self.assertEqual(metrics["cold"]["trigger"]["at"], DAY)

    def test_review_gaps_are_independent(self):
        self.assertEqual(evaluate(self.data)["review_gaps"], ["inception_cost"])
        self.rows.append(dict(self.rows[0], id="self", scope="inception_cost", request="https://example.test/tasks/#event-32-log", pickup="https://example.test/tasks/#event-33-log", outcome="https://example.test/tasks/#event-34-log",
                              reviewer=self.data["owner"]))
        self.rows.remove(next(r for r in self.rows if r.get("scope") == "stall"))
        self.assertEqual(evaluate(self.data)["review_gaps"], ["inception_cost", "stall"])
        self.rows[-1].update(reviewer="peer", outcome_scope="inception_cost", finding="Checked costs.",
                             outcome="https://example.test/tasks/#event-35-log")
        self.assertEqual(evaluate(self.data)["review_gaps"], ["stall"])

    def test_review_documentation(self):
        for field in ("request", "pickup", "outcome", "pickup_at", "request_at", "finding", "outcome_scope"):
            with self.subTest(field=field):
                row = self.rows[0].copy()
                del row[field]
                result = evaluate(dict(self.data, evidence=[row]))
                self.assertIn("inception_code", result["review_gaps"])
        for changes in (dict(reviewer="@OPERATOR "), dict(independent=1), dict(reviewer=" "),
                        dict(outcome_scope="inception_cost"), dict(request="unsupported"),
                        dict(pickup_at=61), dict(pickup=self.rows[0]["request"])):
            with self.subTest(changes=changes):
                result = evaluate(dict(self.data, evidence=[dict(self.rows[0], **changes)]))
                self.assertIn("inception_code", result["review_gaps"])
        with self.assertRaisesRegex(ValueError, "Unknown review scope"):
            evaluate(dict(self.data, evidence=[dict(self.rows[0], scope="approved")]))

    def test_cost_timing_and_reused_outcome(self):
        code = self.rows[0]
        cost = dict(code, id="cost", request="https://example.test/tasks/#event-37-log", pickup="https://example.test/tasks/#event-38-log", scope="inception_cost", outcome_scope="inception_cost")
        self.assertIn("inception_cost", evaluate(dict(self.data, evidence=[code, cost]))["review_gaps"])
        cost.update(outcome="https://example.test/tasks/#event-36-log", finding="Reviewed the CPU breakdown.")
        due = self.data["pilot_at"]
        for at, expected in ((due, []), (due + 1, ["late"])):
            cost.update(at=at, received=at)
            result = evaluate(dict(self.data, evidence=self.rows + [cost]))
            self.assertEqual(result["review_phases"][1]["records"][0]["issues"], expected)
            self.assertEqual("inception_cost" in result["review_gaps"], bool(expected))
            self.assertNotIn("inception_code", result["review_gaps"])
            self.assertEqual(result["current"], evaluate(self.data)["current"])
        cost.update(received=self.data["as_of"] + 1)
        self.assertEqual(evaluate(dict(self.data, evidence=[cost]))["review_phases"][1]["status"], "missing")
        result = evaluate(dict(self.data, pilot_ref=None))
        self.assertIn("inception_code", result["review_gaps"])
        stall = next(r for r in self.rows if r.get("scope") == "stall")
        self.assertIn("stall", evaluate(dict(self.data, evidence=[dict(stall, stall_at=stall["at"])]))["review_gaps"])

    def test_reference_identity_across_phases(self):
        fields = ("request", "pickup", "outcome")
        base = "https://board.test/tasks/#event-"
        code = dict(self.rows[0], request=base+"701-log", pickup=base+"702-log",
                    outcome=base+"703-log")
        cost = dict(code, id="cost", scope="inception_cost", outcome_scope="inception_cost",
                    request=base+"123-log", pickup=base+"124-log", outcome=base+"125-log",
                    finding="Checked costs.")

        def gaps(*rows):
            result = evaluate(dict(self.data, evidence=list(rows)))
            self.assertEqual(result, evaluate(dict(self.data, evidence=list(reversed(rows)))))
            return result["review_gaps"]

        self.assertEqual(gaps(code, cost, code.copy()), ["stall"])
        for authority in ("HTTPS://board.test", "https://BOARD.test", "https://board.test:443"):
            for source in fields:
                alias = code[source].replace("https://board.test", authority)
                for target in fields:
                    with self.subTest(authority=authority, source=source, target=target):
                        self.assertEqual(gaps(code, dict(cost, **{target: alias})),
                                         ["inception_code", "inception_cost", "stall"])
                        if source != target:
                            self.assertEqual(gaps(dict(code, **{target: alias}), cost),
                                             ["inception_code", "stall"])
        for original, replacement in (("tasks", "Tasks"), ("board.test", "other.test"), ("test/", "test:8443/")):
            changed = code["outcome"].replace(original, replacement)
            self.assertEqual(gaps(code, dict(cost, outcome=changed)), ["stall"])

    def test_activity_context_and_mount(self):
        fields = ("request", "pickup", "outcome")
        code = dict(self.rows[0])
        for field, event in zip(fields, (701, 702, 703)):
            code[field] = f"https://board.test/tasks/#event-{event}-log"
        cost = dict(code, id="cost", scope="inception_cost", outcome_scope="inception_cost",
                    request="https://example.test/tasks/#event-37-log", pickup="https://example.test/tasks/#event-38-log",
                    outcome="https://example.test/tasks/#event-39-log", finding="Synthetic cost claim")
        for source in fields:
            link = code[source]
            for alias in (link+"?project=T", link.replace("#", "?v=1#"),
                          link.replace("/tasks/", "/tasks/./"),
                          link.replace("board.test/tasks/", "BOARD.test:443/tmp/../tasks/./?x")
                          + "?project=T"):
                for target in fields:
                    with self.subTest(source=source, target=target, alias=alias):
                        other = dict(cost, **{target: alias})
                        for rows in ([code, other], [other, code]):
                            result = evaluate(dict(self.data, evidence=rows))
                            self.assertEqual(result["review_gaps"], ["inception_code", "inception_cost", "stall"])
                        if source != target:
                            changed = dict(code, **{target: alias})
                            self.assertIn("inception_code", evaluate(dict(self.data, evidence=[changed]))["review_gaps"])
        for anchor in ("event-0-log", "event-01-log", "event-9007199254740992-log",
                       "event-1-Log", "event-1-log-extra", "event-1", "event-%31-log", "%65vent-1-log"):
            bad = dict(code, outcome="https://board.test/tasks/#"+anchor)
            self.assertIn("inception_code", evaluate(dict(self.data, evidence=[bad]))["review_gaps"])
        distinct = dict(cost, outcome=code["outcome"].replace("703", "704"))
        self.assertEqual(evaluate(dict(self.data, evidence=[code, distinct]))["review_gaps"], ["stall"])

    def test_documents_are_distinct_but_cannot_certify_review(self):
        docs = ["https://docs.example/guide#"+a for a in ("event-notes", "event-Notes", "Notes", "notes")]
        keys = {reference_key(v, set()) for v in docs}
        self.assertEqual(len(keys), len(docs))
        self.assertTrue(all(k and k[0] == "document" for k in keys))
        for doc in docs:
            row = dict(self.rows[0], outcome=doc)
            result = evaluate(dict(self.data, evidence=[row]))
            self.assertIn("inception_code", result["review_gaps"])
            self.assertEqual(result["review_phases"][0]["records"][0]["outcome"], doc)

    def test_declared_dns_only(self):
        for host in ("127.0.0.1", "127.1", "0x7f000001", "2130706433", "0177.0.0.1",
                     "[::1]", "[0:0:0:0:0:0:0:1]", "ex%61mple.test", "example.test."):
            base = "https://"+host+"/tasks/"
            row = dict(self.rows[0], outcome=base+"#event-333-log")
            data = dict(self.data, evidence=[row])
            self.assertIn("inception_code", report(data, trusted_mounts=(*TRUSTED, base))["review_gaps"])
        for link in ("https://unknown.test/tasks/", "https://example.test/another/",
                     "https://example.test/tasks//", "https://example.test/%74asks/"):
            row = dict(self.rows[0], request=link+"#event-123-log")
            self.assertIn("inception_code", evaluate(dict(self.data, evidence=[row]))["review_gaps"])
        self.assertEqual(report(dict(self.data, board_mounts=list(TRUSTED)))["review_gaps"],
                         ["inception_code", "inception_cost", "stall"])

    def test_authority_is_separate_from_input(self):
        primary = "https://example.test/tasks/"
        other = "https://second.example/tasks/"
        code = self.rows[0]
        cost = dict(code, id="new", scope="inception_cost", outcome_scope="inception_cost",
                    finding="Synthetic cost claim")
        for role in ("request", "pickup", "outcome"):
            cost[role] = code[role].replace(primary, other)
        rows = self.rows + [cost]
        for ordered in (rows, rows[::-1]):
            for supplied in ([primary, other], [], None, other, {"mount": other}):
                data = dict(self.data, evidence=ordered, board_mounts=supplied)
                self.assertEqual(report(data)["review_gaps"], ["inception_code", "inception_cost", "stall"])
                self.assertEqual(report(data, trusted_mounts=[primary])["review_gaps"], ["inception_cost"])
                self.assertEqual(report(data, trusted_mounts=[primary, other])["review_gaps"], [])

    def test_unknown_cost_and_zero(self):
        self.assertEqual(report(self.data)["cost"]["other_cpu_points"], 0.6)
        self.data.pop("cost")
        self.assertTrue(all(v is None for v in report(self.data)["cost"].values()))
        self.data["cost"] = {"total_cpu_pct": 0, "sender_cpu_pct": 0}
        self.assertEqual(report(self.data)["cost"]["other_cpu_points"], 0)

    def test_partial_cost_is_not_an_estimated_total(self):
        self.data["cost"] = {"total_cpu_pct": 4, "money": {"amount": 1}}
        with self.assertRaises(ValueError):
            report(self.data)
        self.data["cost"]["money"]["currency"] = "USD"
        self.assertIsNone(report(self.data)["cost"]["other_cpu_points"])

    def test_require_removal_and_two_or_three_choices(self):
        options = self.data["alternatives"]
        self.assertEqual(len(report(self.data)["alternatives"]), 3)
        options.pop(1)
        self.assertEqual(len(report(self.data)["alternatives"]), 2)
        options[-1]["action"] = "measure"
        with self.assertRaises(ValueError):
            report(self.data)

    def check_type_conflicts(self, row, field, other_id):
        for flag, integer in ((True, 1), (False, 0)):
            for left, right in ((flag, integer), (integer, flag)):
                with self.subTest(field=field, first=left, second=right, other_id=other_id):
                    self.rows[:] = [{**row, field: left}, {**row, "id": other_id, field: right}]
                    conflict = "id" if other_id == row["id"] else "round"
                    expected = "conflicting " + conflict
                    if field == "at" and conflict == "round":
                        # Distinct receipts each pass through time validation first.
                        expected = "Invalid evidence time"
                    with self.assertRaisesRegex(ValueError, expected):
                        report(self.data)

    def test_structured_recipe_cannot_reset_clock(self):
        for spec, final in ((True, 1), (1, True), (False, 0), (0, False)):
            with self.subTest(spec=spec, final=final):
                self.data["metrics"]["cpu"]["recipe"] = {"mode": spec}
                self.rows[:] = [dict(self.first, value=3, recipe={"mode": final})]
                with self.assertRaisesRegex(ValueError, "recipe"):
                    report(self.data)

    def test_recipe_required_on_each_spec_and_final(self):
        for side in ("spec", "final"):
            for bad in (None, "", "  \t\n", 1, 0.5, True, ["busy"], {"mode": 1}):
                with self.subTest(side=side, bad=bad):
                    spec = self.data["metrics"]["cpu"]
                    spec["recipe"] = self.first["recipe"]
                    self.rows[:] = [self.first.copy()]
                    target = spec if side == "spec" else self.rows[0]
                    if bad is None:
                        del target["recipe"]
                    else:
                        target["recipe"] = bad
                    with self.assertRaisesRegex(ValueError, "recipe"):
                        report(self.data)

    def test_recipe_match_is_exact(self):
        recipe = self.first["recipe"]
        for other in (recipe.upper(), recipe + " ", "other"):
            with self.subTest(other=other):
                self.rows[:] = [dict(self.first, value=3, recipe=other)]
                self.assertEqual(self.cpu()["attempts"][0]["result"], "inconclusive")
                self.assertEqual(self.cpu()["deadline"], DAY)
        self.rows[:] = [dict(self.first, value=3)]
        self.assertEqual(self.cpu()["attempts"][0]["result"], "improved")
        self.assertEqual(self.cpu()["deadline"], DAY + self.first["at"])

    def test_type_conflicts_on_receipts_and_finals(self):
        for other_id in (self.first["id"], "another"):
            for field in ("live", "matched", "value", "bins", "events", "at"):
                self.check_type_conflicts(dict(self.first, value=3), field, other_id)

    def test_review_independence_conflict(self):
        review = self.rows[0]
        self.check_type_conflicts(review, "independent", review["id"])

    def test_valid_duplicates_ignore_object_key_order(self):
        reordered = dict(reversed(list(self.first.items())))
        self.rows[:] = [self.first, reordered, dict(reordered, id="another", received=4000)]
        original = report(self.data)
        self.rows.reverse()
        self.assertEqual(report(self.data), original)
        attempt, = self.cpu()["attempts"]
        self.assertEqual(attempt["evidence"], sorted([self.first["id"], "another"]))

    def test_duplicate_json_keys_rejected_before_assessment(self):
        for raw in ('{"owner":"a","owner":"a"}',
                    r'{"evidence":[{"live":true,"l\u0069ve":1}]}'):
            with self.subTest(raw=raw):
                result = subprocess.run(
                    [sys.executable, "-B", str(Path(__file__).with_name("report.py"))],
                    input=raw, text=True, capture_output=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Duplicate JSON key", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_conflicting_receipt_or_round(self):
        for identity in (self.first["id"], "other"):
            self.rows[:] = [self.first, dict(self.first, id=identity, value=2)]
            with self.assertRaises(ValueError):
                report(self.data)


if __name__ == "__main__":
    unittest.main()
