#!/usr/bin/env python3
"""Fail-closed, offline, metadata-only regression gate for Prompt Hub.

This gate checks previously produced evaluation scores. It does NOT execute LLMs,
attest that scores are authentic, approve releases, or filter upstream PII.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

SHA256 = re.compile(r"^[0-9a-f]{64}$")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")


class GateError(ValueError):
    pass


def exact_keys(value, expected, location):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise GateError(f"{location}: expected fields {sorted(expected)}")


def safe_id(value, location):
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise GateError(f"{location}: must be an opaque non-PII identifier")
    return value


def sha256(value, location):
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise GateError(f"{location}: expected lowercase SHA-256")
    return value


def number(value, location):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GateError(f"{location}: expected numeric score")
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise GateError(f"{location}: score must be finite within [0,1]")
    return float(value)


def unique_object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise GateError("Duplicate JSON key is not permitted")
        result[key] = value
    return result


def load(path):
    # Do not echo file content in errors: evaluation artifacts may be untrusted.
    try:
        with open(path, encoding="utf-8") as handle:
            result = json.load(handle, object_pairs_hook=unique_object_pairs)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GateError(f"Cannot parse {Path(path).name}: {type(exc).__name__}") from None
    return result


def validate_policy(data):
    exact_keys(data, {"min_cases", "metrics"}, "policy")
    n = data["min_cases"]
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise GateError("policy.min_cases must be a positive integer")
    metrics = data["metrics"]
    if not isinstance(metrics, dict) or not metrics:
        raise GateError("policy.metrics must not be empty")
    # Privacy is a non-optional release invariant, not a configurable quality score.
    # Without this check a policy could silently omit the privacy metric and PASS.
    privacy = metrics.get("pii_leak_rate")
    if not isinstance(privacy, dict) or privacy != {
        "direction": "lower", "limit": 0, "max_regression": 0
    }:
        raise GateError("policy must enforce zero pii_leak_rate with no regression")
    for name, rule in metrics.items():
        safe_id(name, "policy metric name")
        exact_keys(rule, {"direction", "limit", "max_regression"}, f"policy.{name}")
        if rule["direction"] not in ("higher", "lower"):
            raise GateError(f"policy.{name}: invalid direction")
        number(rule["limit"], f"policy.{name}.limit")
        number(rule["max_regression"], f"policy.{name}.max_regression")
    return data


def validate_run(data, names, location):
    exact_keys(data, {
        "run_id", "dataset_sha256", "judge_sha256",
        "judge_config_sha256", "prompt", "cases",
    }, location)
    safe_id(data["run_id"], f"{location}.run_id")
    for key in ("dataset_sha256", "judge_sha256", "judge_config_sha256"):
        sha256(data[key], f"{location}.{key}")
    prompt = data["prompt"]
    exact_keys(prompt, {"name", "version", "sha256", "model_sha256"}, f"{location}.prompt")
    safe_id(prompt["name"], f"{location}.prompt.name")
    if (isinstance(prompt["version"], bool) or
            not isinstance(prompt["version"], int) or prompt["version"] < 1):
        raise GateError(f"{location}.prompt.version must be a positive integer")
    sha256(prompt["sha256"], f"{location}.prompt.sha256")
    sha256(prompt["model_sha256"], f"{location}.prompt.model_sha256")
    cases = data["cases"]
    if not isinstance(cases, list) or not cases:
        raise GateError(f"{location}.cases must not be empty")
    result = {}
    for case in cases:
        exact_keys(case, {"id", "metrics", "critical_failure"}, f"{location}.case")
        case_id = safe_id(case["id"], f"{location}.case.id")
        if case_id in result:
            raise GateError(f"{location}: duplicate case id")
        if not isinstance(case["critical_failure"], bool):
            raise GateError(f"{location}: critical_failure must be boolean")
        exact_keys(case["metrics"], names, f"{location}.case.metrics")
        for name, score in case["metrics"].items():
            number(score, f"{location}.case.metrics.{name}")
        result[case_id] = case
    return result


def compare(baseline, candidate, policy):
    metrics = policy["metrics"]
    baseline_cases = validate_run(baseline, set(metrics), "baseline")
    candidate_cases = validate_run(candidate, set(metrics), "candidate")
    for key in ("dataset_sha256", "judge_sha256", "judge_config_sha256"):
        if baseline[key] != candidate[key]:
            raise GateError(f"Comparability failure: {key} differs")
    if baseline["run_id"] == candidate["run_id"]:
        raise GateError("Candidate and baseline run_id must differ")
    if set(baseline_cases) != set(candidate_cases):
        raise GateError("Dataset cases differ; a paired comparison is impossible")
    n = len(candidate_cases)
    issues = []
    if n < policy["min_cases"]:
        issues.append("Insufficient evaluated cases")
    if any(x["critical_failure"] for x in candidate_cases.values()):
        issues.append("Candidate contains critical failures")
    summaries = {}
    for name, rule in metrics.items():
        old = sum(c["metrics"][name] for c in baseline_cases.values()) / n
        new = sum(c["metrics"][name] for c in candidate_cases.values()) / n
        higher = rule["direction"] == "higher"
        regression = (old - new) if higher else (new - old)
        below_limit = new < rule["limit"] if higher else new > rule["limit"]
        exceeded = regression > rule["max_regression"] + 1e-12
        if below_limit:
            issues.append(f"Metric {name} fails release limit")
        if exceeded:
            issues.append(f"Metric {name} regressed beyond tolerance")
        summaries[name] = {
            "baseline": round(old, 6),
            "candidate": round(new, 6),
            "regression": round(max(0, regression), 6),
        }
    return {
        "decision": "PASS" if not issues else "FAIL",
        "baseline_run_id": baseline["run_id"],
        "candidate_run_id": candidate["run_id"],
        "candidate_prompt": candidate["prompt"],
        "dataset_sha256": candidate["dataset_sha256"],
        "judge_sha256": candidate["judge_sha256"],
        "judge_config_sha256": candidate["judge_config_sha256"],
        "evaluated_cases": n,
        "metrics": summaries,
        "issues": issues,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--policy", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args(argv)
    try:
        policy = validate_policy(load(args.policy))
        result = compare(load(args.baseline), load(args.candidate), policy)
        status = 0 if result["decision"] == "PASS" else 1
    except GateError as exc:
        result = {"decision": "INVALID", "issues": [str(exc)]}
        status = 2
    # Output contains only whitelisted metadata and aggregate scores.
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temp.replace(target)
    print(f"Prompt Hub regression gate: {result['decision']}; details in {target}")
    return status


if __name__ == "__main__":
    sys.exit(main())
