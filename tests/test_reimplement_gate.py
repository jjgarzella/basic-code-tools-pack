"""Exercise the executable gate without a live city or benchmark hardware."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


GATE = Path(__file__).resolve().parents[1] / "formulas" / "lib" / "reimplement-gate.py"


class GateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.worktree = self.root / "candidate"
        self.artifacts = self.root / "reimplement"
        self.artifacts.mkdir()
        self.worktree.mkdir()
        self.git("init", "--quiet")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "--quiet", "--allow-empty", "--message", "fixture")
        self.commit = self.git("rev-parse", "HEAD").strip()
        self.protocol = {"margin": 0.03, "cases": [
            {"id": "cpu-small", "availability": "ready", "device": "host-1/cpu",
             "reference": "reference-r1"}
        ]}
        self.row = {"id": "cpu-small", "reference": "reference-r1",
                    "reference_device": "host-1/cpu", "candidate_device": "host-1/cpu",
                    "cost_ratio_interval": [0.99, 1.03]}

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.worktree, text=True)

    def receipt(self, attempt, *, rows=None, correctness="pass", commit=None):
        data = json.dumps(self.protocol).encode()
        digest = hashlib.sha256(data).hexdigest()
        (self.artifacts / "protocol.json").write_bytes(data)
        (self.artifacts / "protocol.sha256").write_text(digest + "\n")
        (self.artifacts / f"attempt-{attempt}.json").write_text(json.dumps({
            "protocol_sha256": digest,
            "candidate_commit": commit if commit is not None else self.commit,
            "correctness": correctness,
            "cases": [self.row] if rows is None else rows,
        }))

    def run_gate(self, attempt):
        result = subprocess.run(
            [str(GATE)], check=False, capture_output=True, text=True, env={
                **os.environ, "GC_ITERATION": str(attempt),
                "GC_MOLECULE_DIR": str(self.root), "GC_WORK_DIR": str(self.worktree),
            },
        )
        self.assertEqual(result.stderr, "")
        decision = json.loads((self.artifacts / "decision.json").read_text())
        self.assertEqual(json.loads(result.stdout), decision)
        return result.returncode, decision

    def test_inclusive_margin_meets_target(self):
        self.receipt(1)
        code, decision = self.run_gate(1)
        self.assertEqual(code, 0)
        self.assertEqual(decision["outcome"], "target-met")
        self.assertEqual(decision["cases"]["cpu-small"], "within-margin")

    def test_behind_and_overlapping_intervals_finish_at_cap(self):
        for lower, outcome in ((1.04, "behind"), (1.01, "inconclusive")):
            with self.subTest(outcome=outcome):
                self.row["cost_ratio_interval"] = [lower, 1.07]
                for attempt, code in ((1, 1), (4, 0)):
                    self.receipt(attempt)
                    actual, decision = self.run_gate(attempt)
                    self.assertEqual(actual, code)
                    self.assertEqual(decision["outcome"], outcome)
                    self.assertEqual(decision["terminal"], code == 0)

    def test_unavailable_baseline_still_delivers_correctness_record(self):
        self.protocol["cases"] = [{"id": "cpu-small", "availability": "unavailable"}]
        self.receipt(1, rows=[])
        code, decision = self.run_gate(1)
        self.assertEqual(code, 0)
        self.assertEqual(decision["outcome"], "inconclusive")
        self.assertEqual(decision["correctness"], "pass")
        self.assertEqual(decision["cases"]["cpu-small"], "unavailable")

    def test_failed_correctness_cannot_be_rescued_by_fast_measurement(self):
        self.receipt(4, correctness="fail")
        code, decision = self.run_gate(4)
        self.assertEqual(code, 0)
        self.assertEqual(decision["outcome"], "correctness-failed")

    def test_available_case_meets_target_with_other_device_unavailable(self):
        self.protocol["cases"].append({"id": "gpu-small", "availability": "unavailable"})
        self.receipt(1)
        code, decision = self.run_gate(1)
        self.assertEqual(code, 0)
        self.assertEqual(decision["outcome"], "inconclusive")
        self.assertEqual(decision["cases"], {
            "cpu-small": "within-margin", "gpu-small": "unavailable",
        })

    def test_stale_and_unmatched_measurements_cannot_pass(self):
        self.receipt(1, commit="older-candidate")
        code, decision = self.run_gate(1)
        self.assertEqual(code, 1)
        self.assertIn("different protocol or candidate commit", decision["detail"])
        self.row["candidate_device"] = "host-2/cpu"
        self.receipt(1)
        code, decision = self.run_gate(1)
        self.assertEqual(code, 1)
        self.assertIn("does not match the pinned reference and physical device", decision["detail"])

    def test_changed_protocol_cannot_pass_seal(self):
        self.receipt(1)
        with (self.artifacts / "protocol.json").open("a") as protocol:
            protocol.write("\n")
        code, decision = self.run_gate(1)
        self.assertEqual(code, 1)
        self.assertIn("protocol differs", decision["detail"])


if __name__ == "__main__":
    unittest.main()
