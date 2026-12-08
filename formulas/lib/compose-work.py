#!/usr/bin/env python3
"""Pin, dispatch, and integrate a same-rig implementation plan."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


CONVOY = "mol-polecat-implement-convoy"
SCOPE = "scope-implement-integrate"
RESULT = "composition.result"
CONVOY_RESULT = "gc.implementation_convoy.result.v1"


def command(args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def gc(*args):
    rig = os.environ["GC_RIG"]
    return command(["gc", "--rig", rig, *args])


def bead(bead_id):
    result = json.loads(gc("bd", "show", bead_id, "--json"))
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    if not isinstance(result, dict) or result.get("id") != bead_id:
        raise ValueError(f"unexpected bead result for {bead_id}")
    return result


def metadata(value):
    return value.get("metadata") or {}


def step_for(root, logical_id):
    rows = json.loads(gc(
        "bd", "list", "--all", "--include-ephemeral", "--limit", "0", "--json",
        "--metadata-field", f"gc.root_bead_id={root}",
    ))
    matches = [
        row["id"] for row in rows
        if metadata(row).get("gc.step_id", "").split(".")[-1] == logical_id
    ]
    if len(matches) != 1:
        raise ValueError(f"{root} has {len(matches)} steps named {logical_id}")
    return matches[0]


def update(bead_id, fields, *flags):
    args = ["bd", "update", bead_id, *flags]
    for key, value in fields.items():
        args += ["--set-metadata", f"{key}={value}"]
    gc(*args)


def git(repo, *args):
    return command(["git", "-C", str(repo), *args])


def full_commit(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        raise ValueError(f"expected a full Git object ID, got {value!r}")
    return value


def revision(repo, ref):
    return full_commit(git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"))


def exists(repo, ref):
    return subprocess.run(
        ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", ref], check=False,
    ).returncode == 0


def ancestor(repo, old, new):
    if subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", old, new], check=False,
    ).returncode != 0:
        raise ValueError(f"{new} does not descend from {old}")


def ensure_clean(repo):
    if git(repo, "status", "--porcelain"):
        raise ValueError(f"dirty worktree {repo}")


def workflow_context():
    step = command(["gc", "hook", "current", "--id-only"])
    step_meta = metadata(bead(step))
    root = step_meta["gc.root_bead_id"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", root):
        raise ValueError(f"invalid workflow ID {root!r}")
    root_meta = metadata(bead(root))
    if root_meta.get("gc.kind") != "workflow":
        raise ValueError(f"{root} is not a workflow root")
    variables = {key[7:]: value for key, value in root_meta.items() if key.startswith("gc.var.")}
    city = Path(os.environ.get("GC_CITY_PATH") or os.environ["GC_CITY"]).resolve(strict=True)
    repo = Path(variables["target_repo"])
    if not repo.is_absolute():
        raise ValueError("target_repo must be an absolute local Git path")
    repo = repo.resolve(strict=True)
    git(repo, "rev-parse", "--git-common-dir")
    return step, root, root_meta, variables, city, repo


def pin_base(repo, root, base):
    branch = f"composition/{root}/base"
    ref = f"refs/heads/{branch}"
    remote_ref = f"refs/remotes/origin/{branch}"
    if exists(repo, remote_ref):
        raise ValueError(f"private base branch collides with remote ref {remote_ref}")
    if not exists(repo, ref):
        git(repo, "update-ref", ref, base, "0" * len(base))
    if revision(repo, ref) != base:
        raise ValueError(f"private base branch {branch} moved")
    return branch


def read_plan(data, rig, scope_only=False):
    plan = json.loads(data)
    if not isinstance(plan, dict) or set(plan) != {"launches"}:
        raise ValueError("plan must contain only launches")
    launches = plan["launches"]
    if not isinstance(launches, list) or not launches:
        raise ValueError("plan must have at least one launch")
    targets = set()
    for launch in launches:
        if not isinstance(launch, dict) or set(launch) != {"convoy", "formula", "target"}:
            raise ValueError("each launch needs convoy, formula and target")
        convoy, formula, target = (launch[k] for k in ("convoy", "formula", "target"))
        if not isinstance(convoy, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", convoy):
            raise ValueError(f"invalid convoy ID {convoy!r}")
        if convoy in targets:
            raise ValueError(f"convoy {convoy} used more than once")
        targets.add(convoy)
        if formula not in ({CONVOY} if scope_only else {CONVOY, SCOPE}):
            raise ValueError(f"unsupported child formula {formula!r}")
        if not isinstance(target, str) or not target.startswith(f"{rig}/") or not target.split("/", 1)[1]:
            raise ValueError(f"child target must be an agent in rig {rig}")
    return launches


def find_child(launch, expected_vars):
    rows = json.loads(gc(
        "bd", "list", "--all", "--include-ephemeral", "--limit", "0", "--json",
        "--metadata-field", f"gc.input_convoy_id={launch['convoy']}",
        "--metadata-field", f"gc.formula_name={launch['formula']}",
    ))
    if len(rows) > 1:
        raise ValueError(f"ambiguous workflows for convoy {launch['convoy']}")
    if not rows:
        return None
    child = rows[0]
    check_child_binding(child, launch, expected_vars)
    return child["id"]


def check_child_binding(child, launch, expected_vars):
    info = metadata(child)
    if (
        info.get("gc.kind") != "workflow"
        or info.get("gc.input_convoy_id") != launch["convoy"]
        or info.get("gc.formula_name") != launch["formula"]
        or info.get("gc.routed_to") != launch["target"]
        or any(info.get(f"gc.var.{key}") != value for key, value in expected_vars.items())
    ):
        raise ValueError(f"workflow {child['id']} does not match the pinned child invocation")


def launch_child(launch, variables):
    child = find_child(launch, variables)
    if child:
        return child
    args = ["sling", launch["target"], launch["convoy"], "--on", launch["formula"], "--json"]
    for key, value in variables.items():
        args += ["--var", f"{key}={value}"]
    try:
        result = json.loads(gc(*args))
    except subprocess.CalledProcessError:
        # A retry can race a successful prior sling. Recover only an exact match.
        child = find_child(launch, variables)
        if child:
            return child
        raise
    child = result["workflow_id"]
    check_child_binding(bead(child), launch, variables)
    return child


def child_vars(launch, variables, repo, base, base_branch):
    result = {
        "target_repo": str(repo),
        "base_branch": base_branch,
        "push_remote": variables["push_remote"],
        "test_command": variables["test_command"],
        "review_worker_target": variables["review_worker_target"],
    }
    if launch["formula"] == SCOPE:
        result["base_commit"] = base
    return result


def resolve_base(root, root_meta, variables, repo):
    original = root_meta.get("reimplement.base_commit") or variables.get("base_commit")
    recorded = root_meta.get("composition.base_commit")
    if recorded and original and recorded != original:
        raise ValueError("recorded base disagrees with the workflow pin")
    if recorded or original:
        base = full_commit(recorded or original)
    else:
        branch = variables["base_branch"]
        ref = f"refs/remotes/origin/{branch}"
        if "origin" in git(repo, "remote").splitlines():
            git(repo, "fetch", "origin")
        base = revision(repo, ref if exists(repo, ref) else f"refs/heads/{branch}")
    if revision(repo, base) != base:
        raise ValueError("base object is missing")
    return base, pin_base(repo, root, base)


def pin():
    _, root, root_meta, variables, _, repo = workflow_context()
    base, branch = resolve_base(root, root_meta, variables, repo)
    update(root, {"composition.base_commit": base})
    print(json.dumps({"base_commit": base, "base_branch": branch}))


def dispatch(plan_path, next_step):
    step, root, root_meta, variables, _, repo = workflow_context()
    formula = root_meta["gc.formula_name"]
    if (formula, next_step) not in {(SCOPE, "integrate"), ("reimplement", "initial-candidate")}:
        raise ValueError("unsupported dispatch step")
    if not variables["test_command"].strip():
        raise ValueError("test_command is required for exact-head acceptance")
    data = plan_path.read_bytes()
    launches = read_plan(data, os.environ["GC_RIG"], scope_only=formula == SCOPE)
    base, base_branch = resolve_base(root, root_meta, variables, repo)
    seen_members = set()
    members = {}
    for launch in launches:
        convoy = launch["convoy"]
        if convoy == root_meta["gc.input_convoy_id"]:
            raise ValueError("child launch cannot use its orchestrator's input convoy")
        tracked = set(tracked_members(convoy))
        if not tracked or seen_members.intersection(tracked):
            raise ValueError(f"convoy {convoy} is empty or overlaps another child convoy")
        if launch["formula"] == SCOPE and len(tracked) != 1:
            raise ValueError(f"scope convoy {convoy} needs exactly one scope assignment")
        members[convoy] = sorted(tracked)
        seen_members.update(tracked)
    digest = hashlib.sha256(data).hexdigest()
    previous = root_meta.get("composition.plan_sha256")
    if previous and previous != digest:
        raise ValueError("work plan changed after dispatch began")
    membership = json.dumps(members, sort_keys=True, separators=(",", ":"))
    previous_members = root_meta.get("composition.members")
    if previous_members and previous_members != membership:
        raise ValueError("work convoy membership changed after dispatch began")
    update(root, {
        "composition.base_commit": base, "composition.plan_sha256": digest,
        "composition.members": membership,
    })
    downstream = step_for(root, next_step)
    receipts = []
    for launch in launches:
        required = child_vars(launch, variables, repo, base, base_branch)
        child = launch_child(launch, required)
        if child == root:
            raise ValueError("workflow cannot wait on itself")
        gc("bd", "dep", "add", downstream, child, "--type", "blocks")
        receipts.append({**launch, "workflow": child})
    update(root, {"composition.children": json.dumps(receipts, separators=(",", ":"))})
    update(step, {"gc.outcome": "pass"}, "--status=closed")


def closed_pass(child):
    if child.get("status") != "closed" or metadata(child).get("gc.outcome") != "pass":
        raise ValueError(f"child workflow {child['id']} has no passing terminal result")


def worktree(repo, city, root, base):
    path = city / ".gc" / "worktrees" / "composition" / root
    branch = f"composition/{root}/candidate"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        git(repo, "worktree", "add", "-b", branch, str(path), base)
    expected = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    actual = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if Path(expected).resolve() != Path(actual).resolve() or git(path, "branch", "--show-current") != branch:
        raise ValueError(f"{path} is not the workflow's owned worktree")
    if Path(git(path, "rev-parse", "--show-toplevel")).resolve() != path.resolve():
        raise ValueError(f"{path} is not a worktree root")
    ensure_clean(path)
    ancestor(path, base, revision(path, "HEAD"))
    return path, branch


def merge_candidates(path, base, commits, test_command):
    ancestor(path, base, revision(path, "HEAD"))
    # On resume, extra history must consist of merges of the reviewed commits.
    history = git(path, "rev-list", "--parents", "HEAD", "--not", base, *commits)
    for line in history.splitlines():
        parts = line.split()
        if len(parts) != 3 or parts[2] not in commits:
            raise ValueError("unexpected commits in the integration worktree")
    for commit in commits:
        ancestor(path, base, commit)
        try:
            git(path, "merge", "--no-edit", commit)
        except subprocess.CalledProcessError as error:
            directory = Path(git(path, "rev-parse", "--absolute-git-dir"))
            if (directory / "MERGE_HEAD").is_file():
                conflicts = git(path, "diff", "--name-only", "--diff-filter=U")
                git(path, "merge", "--abort")
                raise ValueError(f"cannot integrate {commit}; conflicting paths: {conflicts}") from error
            raise
    ensure_clean(path)
    head = revision(path, "HEAD")
    subprocess.run(["sh", "-c", test_command], cwd=path, check=True)
    ensure_clean(path)
    if revision(path, "HEAD") != head:
        raise ValueError("test command changed the candidate head")
    return head


def tracked_members(convoy):
    status = json.loads(gc("convoy", "status", convoy, "--json"))
    if status["convoy"]["id"] != convoy:
        raise ValueError(f"{convoy} is not the expected convoy")
    return [item["id"] for item in status["children"]]


def checked_ref(repo, remote, branch, commit):
    git(repo, "check-ref-format", "--branch", branch)
    ref = f"refs/heads/{branch}"
    git(repo, "fetch", "--no-write-fetch-head", "--", remote, ref)
    current = git(repo, "ls-remote", "--exit-code", "--refs", "--", remote, ref)
    if current.split() != [commit, ref] or revision(repo, commit) != commit:
        raise ValueError(f"published branch {branch} is no longer at reviewed commit {commit}")


def scope_commit(repo, child, base, test_command):
    result = json.loads(metadata(child)[RESULT])
    branch = result["branch"]
    commit = full_commit(result["commit"])
    if result["base_commit"] != base or result["test_command"] != test_command:
        raise ValueError(f"scope {child['id']} used a different base or test command")
    if result["test_status"] != "pass":
        raise ValueError(f"scope {child['id']} did not pass the pinned checks")
    git(repo, "check-ref-format", "--branch", branch)
    if revision(repo, f"refs/heads/{branch}") != commit:
        raise ValueError(f"scope {child['id']} branch moved after checks")
    return commit


def convoy_commits(repo, child, convoy, base, remote):
    result = json.loads(metadata(child)[CONVOY_RESULT])
    if (
        result["status"] != "ready"
        or result["convoy_id"] != convoy
        or result["schema_version"] != 1
    ):
        raise ValueError(f"workflow {child['id']} has no ready aggregate for convoy {convoy}")
    items = result["items"]
    expected = tracked_members(convoy)
    members = [item["member_id"] for item in items]
    if not expected or set(members) != set(expected) or len(members) != len(expected):
        raise ValueError(f"implementation result does not cover convoy {convoy} exactly")
    commits = []
    for item in items:
        if (
            item["base_commit"] != base
            or item["review_status"] != "pass"
            or item["check_status"] != "pass"
        ):
            raise ValueError(f"{item['member_id']} has no passing review against the pinned base")
        commit = full_commit(item["commit"])
        checked_ref(repo, remote, item["branch"], commit)
        commits.append(commit)
    return commits


def read_children(root_meta, variables, repo, root, base):
    children = json.loads(root_meta["composition.children"])
    if not isinstance(children, list) or not children:
        raise ValueError("no durable child workflow receipts")
    commands = []
    seen = set()
    membership = json.loads(root_meta["composition.members"])
    for launch in children:
        child_id = launch["workflow"]
        if child_id == root or child_id in seen:
            raise ValueError(f"unexpected repeated child workflow {child_id}")
        seen.add(child_id)
        if sorted(tracked_members(launch["convoy"])) != membership[launch["convoy"]]:
            raise ValueError(f"convoy {launch['convoy']} membership changed before integration")
        child = bead(child_id)
        expected = child_vars(launch, variables, repo, base, f"composition/{root}/base")
        check_child_binding(child, launch, expected)
        closed_pass(child)
        if launch["formula"] == SCOPE:
            commands.append(scope_commit(repo, child, base, variables["test_command"]))
        elif launch["formula"] == CONVOY:
            commands.extend(convoy_commits(repo, child, launch["convoy"], base, variables["push_remote"]))
        else:
            raise ValueError(f"unexpected child formula {launch['formula']}")
    return list(dict.fromkeys(commands))


def adopt_candidate(repo, root, root_meta, base, candidate):
    path = Path(root_meta["reimplement.worktree"]).resolve(strict=True)
    branch = root_meta["reimplement.branch"]
    shared_repo = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    candidate_repo = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if (
        branch != f"reimplement/{root}"
        or git(path, "branch", "--show-current") != branch
        or Path(shared_repo).resolve() != Path(candidate_repo).resolve()
        or Path(git(path, "rev-parse", "--show-toplevel")).resolve() != path
    ):
        raise ValueError("invalid reimplement candidate worktree")
    ensure_clean(path)
    if revision(path, "HEAD") not in {base, candidate}:
        raise ValueError("reimplement candidate moved before adoption")
    git(path, "merge", "--ff-only", candidate)
    if revision(path, "HEAD") != candidate:
        raise ValueError("failed to adopt the exact tested commit")
    return path, branch


def integrate():
    step, root, root_meta, variables, city, repo = workflow_context()
    formula = root_meta["gc.formula_name"]
    if formula not in {SCOPE, "reimplement"}:
        raise ValueError("unsupported integration workflow")
    try:
        base = full_commit(root_meta["composition.base_commit"])
        commits = read_children(root_meta, variables, repo, root, base)
        path, branch = worktree(repo, city, root, base)
        candidate = merge_candidates(path, base, commits, variables["test_command"])
        if formula == "reimplement":
            path, branch = adopt_candidate(repo, root, root_meta, base, candidate)
    except (KeyError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        update(root, {"composition.failure": str(error)}, "--unset-metadata", RESULT)
        # A subordinate can settle failed so its parent releases the wait and sees
        # the failure. A top-level research run must leave benchmark stages blocked.
        flags = "--status=closed" if formula == SCOPE else "--status=blocked"
        update(step, {"gc.outcome": "fail"}, flags, "--append-notes", str(error))
        raise
    result = {
        "base_commit": base, "commit": candidate, "branch": branch,
        "worktree": str(path), "test_command": variables["test_command"], "test_status": "pass",
    }
    update(root, {RESULT: json.dumps(result, separators=(",", ":"))})
    gc("bd", "update", root, "--unset-metadata", "composition.failure")
    # The agent records the candidate rationale and any residual obligations before closing the step.
    print(json.dumps(result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    launch = commands.add_parser("dispatch")
    launch.add_argument("plan", type=Path)
    launch.add_argument("downstream", choices=["integrate", "initial-candidate"])
    commands.add_parser("integrate")
    commands.add_parser("pin")
    args = parser.parse_args()
    try:
        if args.command == "dispatch":
            dispatch(args.plan, args.downstream)
        elif args.command == "integrate":
            integrate()
        else:
            pin()
    except (KeyError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"compose-work: {error}\n")


if __name__ == "__main__":
    main()
