import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "compose_work", Path(__file__).resolve().parents[1] / "formulas" / "lib" / "compose-work.py"
)
compose = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compose)


class CompositionTest(unittest.TestCase):
    def test_dispatch_adds_native_edges_before_completing(self):
        base = "1" * 40
        launches = [
            {"convoy": "fan-a", "formula": compose.CONVOY, "target": "fantastic/gasvillage.polecat"},
            {"convoy": "fan-b", "formula": compose.SCOPE, "target": "fantastic/mathcats.mathcat"},
        ]
        vars_ = {
            "test_command": "test -e output",
            "push_remote": "origin",
            "review_worker_target": "gasvillage.polecat",
        }
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "plan.json"
            plan.write_text(json.dumps({"launches": launches}))
            root = {"gc.formula_name": "reimplement", "gc.input_convoy_id": "fan-seed"}
            context = ("fan-dispatch", "fan-root", root, vars_, Path(tmp), Path(tmp))
            with (
                patch.dict(os.environ, {"GC_RIG": "fantastic"}),
                patch.object(compose, "workflow_context", return_value=context),
                patch.object(compose, "resolve_base", return_value=(base, "composition/fan-root/base")),
                patch.object(compose, "step_for", return_value="fan-integrate"),
                patch.object(compose, "tracked_members", side_effect=[["fan-unit1"], ["fan-unit2"]]),
                patch.object(compose, "launch_child", side_effect=["fan-child1", "fan-child2"]) as launch,
                patch.object(compose, "gc", side_effect=lambda *args: events.append(args)),
                patch.object(compose, "update", side_effect=lambda *args: events.append(args)),
            ):
                compose.dispatch(plan, "initial-candidate")

        self.assertEqual(launch.call_args_list[1].args[1]["base_commit"], base)
        self.assertEqual(events[1:3], [
            ("bd", "dep", "add", "fan-integrate", "fan-child1", "--type", "blocks"),
            ("bd", "dep", "add", "fan-integrate", "fan-child2", "--type", "blocks"),
        ])
        child_receipts = json.loads(events[3][1]["composition.children"])
        self.assertEqual([item["workflow"] for item in child_receipts], ["fan-child1", "fan-child2"])
        self.assertEqual(events[4], ("fan-dispatch", {"gc.outcome": "pass"}, "--status=closed"))

    def test_child_must_match_inputs_route_and_terminal_outcome(self):
        launch = {"convoy": "fan-a", "formula": compose.SCOPE, "target": "fantastic/mathcats.mathcat"}
        child = {
            "id": "fan-child", "status": "closed",
            "metadata": {
                "gc.kind": "workflow", "gc.input_convoy_id": "fan-a",
                "gc.formula_name": compose.SCOPE, "gc.routed_to": launch["target"],
                "gc.var.base_commit": "1" * 40, "gc.outcome": "pass",
            },
        }
        compose.check_child_binding(child, launch, {"base_commit": "1" * 40})
        compose.closed_pass(child)
        with self.assertRaisesRegex(ValueError, "pinned child"):
            compose.check_child_binding(child, launch, {"base_commit": "2" * 40})
        child["metadata"]["gc.routed_to"] = "fantastic/gasvillage.polecat"
        with self.assertRaisesRegex(ValueError, "pinned child"):
            compose.check_child_binding(child, launch, {"base_commit": "1" * 40})
        child["metadata"]["gc.outcome"] = "fail"
        with self.assertRaisesRegex(ValueError, "terminal"):
            compose.closed_pass(child)

    def test_git_integration_and_stale_scope_are_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            city = Path(tmp)
            repo = city / "repo"
            compose.command(["git", "init", "-q", "-b", "main", str(repo)])
            for key, value in (("name", "Fixture"), ("email", "fixture@example.invalid")):
                compose.git(repo, "config", f"user.{key}", value)
            compose.git(repo, "commit", "--allow-empty", "-qm", "Initialize")
            base = compose.revision(repo, "HEAD")
            commits = []
            for name in ("one", "two"):
                compose.git(repo, "switch", "-qc", name, base)
                (repo / name).touch()
                compose.git(repo, "add", name)
                compose.git(repo, "commit", "-qm", name)
                commits.append(compose.revision(repo, "HEAD"))

            path, branch = compose.worktree(repo, city, "fan-test", base)
            check = "test -f one && test -f two"
            integrated = compose.merge_candidates(path, base, commits, check)
            self.assertEqual(compose.revision(repo, "main"), base)
            self.assertEqual(compose.merge_candidates(path, base, commits, check), integrated)
            child = {
                "id": "fan-scope", "metadata": {compose.RESULT: json.dumps({
                    "base_commit": base, "branch": branch, "commit": integrated,
                    "worktree": str(path), "test_command": check, "test_status": "pass",
                })},
            }
            self.assertEqual(compose.scope_commit(repo, child, base, check), integrated)
            compose.git(path, "commit", "--allow-empty", "-qm", "Changed after check")
            with self.assertRaisesRegex(ValueError, "branch moved"):
                compose.scope_commit(repo, child, base, check)
            with self.assertRaisesRegex(ValueError, "unexpected commits"):
                compose.merge_candidates(path, base, commits, check)

    def test_failed_or_stale_review_cannot_enter_convoy_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            remote = Path(tmp) / "origin.git"
            compose.command(["git", "init", "-q", "-b", "main", str(repo)])
            compose.command(["git", "init", "-q", "--bare", str(remote)])
            for key, value in (("name", "Fixture"), ("email", "fixture@example.invalid")):
                compose.git(repo, "config", f"user.{key}", value)
            compose.git(repo, "commit", "--allow-empty", "-qm", "Initialize")
            base = compose.revision(repo, "HEAD")
            compose.git(repo, "switch", "-qc", "item")
            compose.git(repo, "commit", "--allow-empty", "-qm", "Implementation")
            commit = compose.revision(repo, "HEAD")
            compose.git(repo, "remote", "add", "origin", str(remote))
            compose.git(repo, "push", "origin", "item")

            item = {
                "base_commit": base, "member_id": "fan-item", "branch": "item",
                "commit": commit, "review_status": "pass", "check_status": "pass",
            }

            aggregate = {"schema_version": 1, "status": "ready", "convoy_id": "fan-cvy", "items": [item]}

            with patch.object(compose, "tracked_members", return_value=["fan-item"]):
                def receipt():
                    return {"id": "fan-child", "metadata": {
                        compose.CONVOY_RESULT: json.dumps(aggregate),
                    }}

                self.assertEqual(compose.convoy_commits(repo, receipt(), "fan-cvy", base, "origin"), [commit])
                aggregate["status"] = "failed"
                with self.assertRaisesRegex(ValueError, "no ready aggregate"):
                    compose.convoy_commits(repo, receipt(), "fan-cvy", base, "origin")
                aggregate["status"] = "ready"
                with self.assertRaisesRegex(ValueError, "no ready aggregate"):
                    compose.convoy_commits(repo, receipt(), "fan-different", base, "origin")
                item["review_status"] = "fail"
                with self.assertRaisesRegex(ValueError, "no passing review"):
                    compose.convoy_commits(repo, receipt(), "fan-cvy", base, "origin")
                item["review_status"] = "pass"
                compose.git(repo, "commit", "--allow-empty", "-qm", "Advanced")
                compose.git(repo, "push", "origin", "item")
                with self.assertRaisesRegex(ValueError, "no longer"):
                    compose.convoy_commits(repo, receipt(), "fan-cvy", base, "origin")


if __name__ == "__main__":
    unittest.main()
