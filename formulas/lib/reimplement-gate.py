#!/usr/bin/env python3
"""Classify a matched-device benchmark receipt and bound optimization retries."""

import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


# Gas City does not currently send the controller's attempt cap to exec checks.
# Match max_attempts in reimplement.toml so review runs on a scientific miss.
MAX_ATTEMPTS = 4


def read_json(data):
    parsed = json.loads(data, parse_float=Decimal)
    if not isinstance(parsed, dict):
        raise ValueError("expected a JSON object")
    return parsed


def number(value):
    if not (type(value) is int or isinstance(value, Decimal)):
        raise ValueError("expected a finite number")
    value = Decimal(value)
    if not value.is_finite():
        raise ValueError("expected a finite number")
    return value


def index_cases(data):
    entries = data["cases"]
    if not isinstance(entries, list):
        raise ValueError("expected a cases array")
    cases = {}
    for case in entries:
        key = case["id"]
        if not isinstance(key, str) or not key.strip() or key in cases:
            raise ValueError("case IDs must be unique nonempty strings")
        cases[key] = case
    return cases


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def grade(protocol_path, seal_path, receipt_path, candidate):
    protocol_bytes = protocol_path.read_bytes()
    protocol_sha = hashlib.sha256(protocol_bytes).hexdigest()
    if protocol_sha != seal_path.read_text().strip():
        raise ValueError("protocol differs from its sealed baseline")
    protocol = read_json(protocol_bytes)
    receipt = read_json(receipt_path.read_bytes())
    if receipt["protocol_sha256"] != protocol_sha or receipt["candidate_commit"] != candidate:
        raise ValueError("receipt is for a different protocol or candidate commit")

    margin = number(protocol["margin"])
    if not 0 <= margin < 1:
        raise ValueError("margin must be a fractional slowdown from zero up to one")
    primary = index_cases(protocol)
    measured = index_cases(receipt)
    if not primary or measured.keys() - primary.keys():
        raise ValueError("performance cases must come from the nonempty benchmark protocol")

    results = {}
    for key, case in primary.items():
        status = case["availability"]
        if status not in {"ready", "unavailable"}:
            raise ValueError(f"{key}: invalid baseline availability")
        if status == "ready" and not all(nonempty(case[field]) for field in ("device", "reference")):
            raise ValueError(f"{key}: baseline needs a physical device and pinned reference")
        if key not in measured:
            results[key] = "unavailable" if status == "unavailable" else "unmeasured"
            continue

        row = measured[key]
        if (
            status != "ready"
            or row["reference"] != case["reference"]
            or row["reference_device"] != case["device"]
            or row["candidate_device"] != case["device"]
        ):
            raise ValueError(f"{key}: receipt does not match the pinned reference and physical device")
        lower, upper = map(number, row["cost_ratio_interval"])
        if not 0 < lower <= upper:
            raise ValueError(f"{key}: expected positive ordered interval bounds")
        if upper < 1:
            results[key] = "faster"
        elif upper <= 1 + margin:
            results[key] = "within-margin"
        elif lower > 1 + margin:
            results[key] = "behind"
        else:
            results[key] = "inconclusive"

    correctness = receipt["correctness"]
    if correctness not in {"pass", "fail", "unverified"}:
        raise ValueError("invalid correctness disposition")
    if correctness != "pass":
        outcome = "correctness-failed" if correctness == "fail" else "correctness-unverified"
    elif "behind" in results.values():
        outcome = "behind"
    elif all(value in {"faster", "within-margin"} for value in results.values()):
        outcome = "target-met"
    else:
        outcome = "inconclusive"
    return {
        "candidate_commit": candidate,
        "protocol_sha256": protocol_sha,
        "correctness": correctness,
        "outcome": outcome,
        "cases": results,
    }


def write_decision(artifacts, decision):
    # A racing reader sees the complete old or new decision after a worker resumes.
    with tempfile.NamedTemporaryFile(mode="w", dir=artifacts, delete=False) as output:
        temp_path = Path(output.name)
        try:
            json.dump(decision, output, sort_keys=True, indent=2)
            output.write("\n")
            output.close()
            temp_path.replace(artifacts / "decision.json")
        finally:
            temp_path.unlink(missing_ok=True)


def check():
    iteration = int(os.environ["GC_ITERATION"])
    artifacts = Path(os.environ["GC_MOLECULE_DIR"]) / "reimplement"
    worktree = Path(os.environ["GC_WORK_DIR"])
    candidate = ""
    try:
        candidate = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=worktree, text=True
        ).strip()
        if subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=worktree, text=True
        ).strip():
            raise ValueError("candidate worktree must be clean")
        decision = grade(
            artifacts / "protocol.json",
            artifacts / "protocol.sha256",
            artifacts / f"attempt-{iteration}.json",
            candidate,
        )
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        decision = {
            "candidate_commit": candidate,
            "correctness": "unverified",
            "outcome": "inconclusive",
            "detail": str(error),
            "cases": {},
        }

    terminal_cases = {"faster", "within-margin", "unavailable"}
    terminal = iteration >= MAX_ATTEMPTS or (
        decision["correctness"] == "pass"
        and terminal_cases.issuperset(decision["cases"].values())
    )
    decision.update(attempt=iteration, terminal=terminal)
    write_decision(artifacts, decision)
    print(json.dumps(decision, sort_keys=True))
    return 0 if terminal else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    evaluate = commands.add_parser("grade", help="grade a reviewer's independent receipt")
    evaluate.add_argument("protocol", type=Path)
    evaluate.add_argument("seal", type=Path)
    evaluate.add_argument("receipt", type=Path)
    evaluate.add_argument("candidate")
    args = parser.parse_args()
    try:
        if args.command == "grade":
            print(json.dumps(grade(args.protocol, args.seal, args.receipt, args.candidate), indent=2))
            return 0
        return check()
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"reimplement gate: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
