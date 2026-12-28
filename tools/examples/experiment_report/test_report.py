import json
import subprocess
import sys
from pathlib import Path
import unittest

from tools.examples.experiment_report.report import DAY, report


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
        self.assertEqual(report(self.data)["review_gaps"], ["inception_cost"])
        self.rows.append(dict(self.rows[0], id="self", scope="inception_cost",
                              reviewer=self.data["owner"]))
        self.rows.remove(next(r for r in self.rows if r.get("scope") == "stall"))
        self.assertEqual(report(self.data)["review_gaps"], ["inception_cost", "stall"])
        self.rows[-1]["reviewer"] = "peer"
        self.assertEqual(report(self.data)["review_gaps"], ["stall"])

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
