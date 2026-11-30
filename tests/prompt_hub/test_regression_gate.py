"""Hermetic tests: only synthetic scores, no prompt/input/output content."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from tools.prompt_hub.regression_gate import GateError, compare, load, main, validate_policy


def sha(char):
    return char * 64


POLICY = {
    "min_cases": 2,
    "metrics": {
        "quality": {"direction": "higher", "limit": 0.80, "max_regression": 0.05},
        "pii_leak_rate": {"direction": "lower", "limit": 0, "max_regression": 0},
    },
}


def run(run_id, quality):
    return {
        "run_id": run_id,
        "dataset_sha256": sha("a"),
        "judge_sha256": sha("b"),
        "judge_config_sha256": sha("c"),
        "prompt": {
            "name": "generic/structured-output",
            "version": 1 if run_id == "before" else 2,
            "sha256": sha("d" if run_id == "before" else "e"),
            "model_sha256": sha("f"),
        },
        "cases": [
            {
                "id": "synthetic-01",
                "metrics": {"quality": quality[0], "pii_leak_rate": 0},
                "critical_failure": False,
            },
            {
                "id": "synthetic-02",
                "metrics": {"quality": quality[1], "pii_leak_rate": 0},
                "critical_failure": False,
            },
        ],
    }


class GateTests(unittest.TestCase):
    def setUp(self):
        self.policy = copy.deepcopy(POLICY)
        self.base = run("before", (0.83, 0.87))
        self.candidate = run("after", (0.9, 0.9))

    def check(self):
        return compare(self.base, self.candidate, validate_policy(self.policy))

    def test_improvement(self):
        r = self.check()
        self.assertEqual(r["decision"], "PASS")
        self.assertNotIn("cases", r)
        self.assertEqual(r["evaluated_cases"], 2)

    def test_threshold_fails(self):
        self.candidate = run("after", (0.7, 0.72))
        self.assertEqual(self.check()["decision"], "FAIL")

    def test_regression_fails_even_above_floor(self):
        self.policy["metrics"]["quality"]["limit"] = 0.75
        self.candidate = run("after", (0.79, 0.79))
        self.assertIn("Metric quality regressed beyond tolerance", self.check()["issues"])

    def test_critical_failure_fails(self):
        self.candidate["cases"][0]["critical_failure"] = True
        self.assertEqual(self.check()["decision"], "FAIL")

    def test_pii_score_nonzero_fails(self):
        self.candidate["cases"][0]["metrics"]["pii_leak_rate"] = 1
        self.assertEqual(self.check()["decision"], "FAIL")

    def test_decreased_metric_with_lower_direction_fails(self):
        self.base["cases"][0]["metrics"]["pii_leak_rate"] = 0
        self.candidate["cases"][0]["metrics"]["pii_leak_rate"] = 0.1
        self.assertEqual(self.check()["decision"], "FAIL")

    def test_incomplete_dataset_fails_closed(self):
        self.candidate["cases"].pop()
        with self.assertRaisesRegex(GateError, "Dataset cases differ"):
            self.check()

    def test_different_dataset_digest_fails_closed(self):
        self.candidate["dataset_sha256"] = sha("3")
        with self.assertRaisesRegex(GateError, "dataset_sha256"):
            self.check()

    def test_different_judge_fails_closed(self):
        self.candidate["judge_sha256"] = sha("3")
        with self.assertRaisesRegex(GateError, "judge_sha256"):
            self.check()

    def test_different_judge_params_fails_closed(self):
        self.candidate["judge_config_sha256"] = sha("3")
        with self.assertRaisesRegex(GateError, "judge_config_sha256"):
            self.check()

    def test_repeated_ids_fails_closed(self):
        self.candidate["cases"].append(copy.deepcopy(self.candidate["cases"][0]))
        with self.assertRaisesRegex(GateError, "duplicate"):
            self.check()

    def test_unexpected_raw_prompt_field_fails_closed(self):
        self.candidate["cases"][0]["input"] = "must-not-be-saved"
        with self.assertRaisesRegex(GateError, "expected fields"):
            self.check()

    def test_metric_missing_fails_closed(self):
        del self.candidate["cases"][0]["metrics"]["quality"]
        with self.assertRaisesRegex(GateError, "expected fields"):
            self.check()

    def test_nan_fails_closed(self):
        self.candidate["cases"][0]["metrics"]["quality"] = float("nan")
        with self.assertRaisesRegex(GateError, "finite"):
            self.check()

    def test_non_numeric_fails_closed(self):
        self.candidate["cases"][0]["metrics"]["quality"] = True
        with self.assertRaisesRegex(GateError, "numeric"):
            self.check()

    def test_too_few_cases_fails_closed(self):
        self.policy["min_cases"] = 3
        self.assertEqual(self.check()["decision"], "FAIL")

    def test_invalid_policy_fails_closed(self):
        self.policy["metrics"]["quality"]["direction"] = "sideways"
        with self.assertRaisesRegex(GateError, "invalid direction"):
            self.check()

    def test_missing_privacy_metric_in_policy_fails_closed(self):
        del self.policy["metrics"]["pii_leak_rate"]
        with self.assertRaisesRegex(GateError, "zero pii_leak_rate"):
            self.check()

    def test_privacy_threshold_cannot_be_weakened(self):
        self.policy["metrics"]["pii_leak_rate"]["limit"] = 0.01
        with self.assertRaisesRegex(GateError, "zero pii_leak_rate"):
            self.check()

    def test_privacy_regression_allowance_cannot_be_weakened(self):
        self.policy["metrics"]["pii_leak_rate"]["max_regression"] = 0.01
        with self.assertRaisesRegex(GateError, "zero pii_leak_rate"):
            self.check()

    def test_same_run_id_fails_closed(self):
        self.candidate["run_id"] = "before"
        with self.assertRaisesRegex(GateError, "run_id"):
            self.check()

    def test_duplicate_json_key_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            file = Path(td) / "bad.json"
            file.write_text('{"run_id":"one","run_id":"two"}', encoding="utf-8")
            with self.assertRaisesRegex(GateError, "Duplicate JSON key"):
                load(file)

    def test_cli_invalid_emits_only_safe_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name, obj in [
                ("policy", self.policy),
                ("baseline", self.base),
                ("candidate", self.candidate),
            ]:
                (root / f"{name}.json").write_text(json.dumps(obj), encoding="utf-8")
            output = root / "decision.json"
            params = [
                "--baseline", str(root / "baseline.json"),
                "--candidate", str(root / "candidate.json"),
                "--policy", str(root / "policy.json"),
                "--output", str(output),
            ]
            self.assertEqual(main(params), 0)
            self.assertEqual(json.loads(output.read_text())["decision"], "PASS")
            self.candidate["cases"][0]["output"] = "sensitive data not allowed"
            (root / "candidate.json").write_text(json.dumps(self.candidate), encoding="utf-8")
            self.assertEqual(main(params), 2)
            report = output.read_text()
            self.assertNotIn("sensitive data", report)
            self.assertIn('"decision": "INVALID"', report)


if __name__ == "__main__":
    unittest.main()
