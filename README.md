# basic-code-tools

A Gas City **formula pack** of general-purpose code tooling — reusable
coding workflows that rigs can import.

Its first formula, `translate`, ports code and proofs from a source
language/version to a target one under a **ralph loop** (persistent state
in beads + git, fresh worker context per iteration). Executable code and
machine-checked proofs travel the same loop — Curry–Howard: a proof
elaborating and a program compiling are the same event.

`reimplement` implements the same algorithm behind the same contract and
benchmarks it against a pinned implementation on the same physical device.
The implementer can choose different optimization techniques.

The pack defines no agents or named sessions. Import it alongside a
role-providing pack (like `gasvillage`).

## Layout

```
pack.toml                        # pack manifest (schema = 2)
README.md                        # this file
formulas/translate.toml          # the translate formula (graph.v2)
formulas/lib/translate-gate.sh   # the acceptance-gate check-glue ([steps.check])
formulas/reimplement.toml        # the reimplement formula (graph.v2)
formulas/scope-implement-integrate.toml # scope, dispatch and integrate an implementation
formulas/lib/compose-work.py      # shared child-workflow and integration helper
formulas/lib/reimplement-gate.py # exact-head benchmark receipt check
assets/                          # skeleton templates installed into the work_dir
  STYLE.md                       #   idiom guide skeleton (study-target-idiom)
  PORT_PLAN.md                   #   plan skeleton (plan-translation)
  PROGRESS.md                    #   per-iteration progress scaffold
```

## The `translate` formula

### Mental model

One unified ralph loop translates a source unit into a target language.
Each iteration runs in a **fresh worker context**: durable state lives on
the root bead (the `translate.*` metadata) and in the target git worktree,
so every attempt re-derives what it needs from persistent state. The loop
body advances the port and authors the tests that prove it; a check-glue
script (`formulas/lib/translate-gate.sh`) runs after each iteration and
decides **converge / iterate / blocked**.

Both **code** and **proof** targets use the same loop — only the
acceptance rungs differ. `target_kind = auto` resolves to `proof` for a
proof assistant (Lean, Coq, Isabelle, …) and to `code` otherwise.
Cross-kind "formalization" (code→proof, prose→proof) is out of scope for
v1.

### Step DAG

```
load-context → workspace-setup → study-target-idiom → plan-translation
             → translate-loop (ralph [steps.check]) → terminals
```

`load-context` and `study-target-idiom` both feed `plan-translation`. The
loop body is a fresh pool-dispatched worker per iteration. `terminals`
runs once the loop reaches a terminal and owns the durable outcome: a
green run closes the unit bead; a failed/blocked run marks it blocked and
mails the mayor. The loop never spins forever and never auto-closes on
red.

### Formula vars (the "what/where")

| Var | Required | Default | Meaning |
|-----|----------|---------|---------|
| `target_lang` | yes | — | Target language/version to port to (e.g. `rust`, `lean4`). |
| `target_repo` | yes | — | Target repository the translation lands in (path or URL). |
| `source_lang` | no | `auto` | Source language/version. `auto` = detect from the source referenced by the seed. |
| `target_kind` | no | `auto` | `code` \| `proof` \| `auto` (resolves to `proof` for proof assistants). |
| `base_branch` | no | `main` | Branch the change is cut from and measured against. |
| `push_remote` | no | `""` | Remote to push the target branch to. Empty = local-only branch. |
| `notify_target` | no | `""` | Terminal-transition nudge target. Empty = `gasvillage.mayor`. |

`max_attempts` is **not** a var — the ralph loop caps at a literal `30`
(the compiler parses it as an int before variable substitution, so it
cannot be templated). A variant needing a different cap sets its own
literal.

### Rig `formula_vars` (the "how")

These describe HOW to build/run/check the target. Supply them per target
rig via `[rigs.formula_vars]` (overridable per-sling). **An empty command
means "skip that rung."**

| formula_var | Meaning |
|-------------|---------|
| `build_command` | Build/compile the target. |
| `typecheck_command` | Type-check / elaborate (for proofs, the elaboration command, e.g. `lake build`). Rung 1 prefers this over `build_command`. |
| `test_command` | Run the target test suite (ported tests + the persisted differential/instantiation tests). |
| `run_command` | Run the built target (when differential execution needs a full run). |
| `lint_command` | Linter (style rung). |
| `format_command` | Formatter in check mode (style rung). |
| `entry_point` | How to invoke the unit for differential execution. Empty = the loop body writes a wrapper. |
| `axiom_command` | Proof mode: exits 0 iff the target introduces no new axioms beyond the source. Empty = skip the no-new-axioms rung. |

### Seed bead (not vars — read at runtime)

The substantive "what" lives in the **seed bead**, read at runtime, not in
vars. A **light seed suffices**: naming a target is enough to proceed.
Optional detail sharpens the port but is never required —

- golden input/output examples the translation must reproduce;
- a "translate the statement/signature verbatim" directive;
- a source-ref pin (exact commit/tag/path of the source to port from).

`load-context` is defensive: it proceeds on a target-only seed and
escalates only when there is genuinely no target anywhere (neither in the
seed nor in `target_repo`).

### Acceptance gate (the rung ladder)

`formulas/lib/translate-gate.sh` is the graph.v2 `[steps.check]` exec
check. Deterministic rungs run in the script (cwd = the target work_dir);
judgment rungs are decided by the loop body and consumed here as a
per-attempt verdict on the root bead (mirroring `mol-review-loop`'s
`review.verdict` pattern).

1. **Checker accepts** (always): the target compiles / the proof
   elaborates — zero errors, no `sorry`/`admit`/stub tokens on changed
   lines, and (when `axiom_command` is set) no new axioms beyond the
   source.
2. **Ported tests pass** (when the source shipped tests): the target test
   suite runs green.
3. **Differential / instantiation tests**: the persisted target tests
   running green is deterministic (covered by the test command); whether
   the body authored *adequate* differential/instantiation tests is a
   judgment rung → verdict.
4. **Fidelity guard** (judgment): the target signature/statement
   corresponds to the source — same public API for code, same theorem
   statements for proofs (no weakening, no extra hypotheses).
5. **Style** (when configured): a configured formatter (check mode)
   and/or linter runs clean. Qualitative idiom is body guidance, not
   gated here.

Convergence = every applicable deterministic rung green **and** the body's
verdict for this attempt is `pass`.

### Terminals

- **Green** — commit the target + generated tests, close the unit bead,
  drain.
- **Blocked** — a body `blocked` verdict, or 4 consecutive attempts with
  no reduction in failing rungs, ends the loop early
  (`blocked-needs-human`).
- **Capped-fail** — reaching the literal `max_attempts` closes the control
  bead `gc.outcome=fail`.

Blocked and capped-fail both mark the unit bead `blocked`, record the last
failing gate output inline, and mail the mayor (plus the optional
`notify_target` nudge on the terminal transition).

## Wiring a rig

Add an import to the rig in `city.toml`, alongside a role-providing pack,
and supply the target's build/check commands as `formula_vars`:

```toml
[[rigs]]
name = "my-rig"
[rigs.imports.gasvillage]
source = "packs/gasvillage"
[rigs.imports.basic-code-tools]
source = "packs/basic-code-tools"

[rigs.formula_vars]
build_command     = "cargo build"
typecheck_command = "cargo check"
test_command      = "cargo test"
format_command    = "cargo fmt --check"
lint_command      = "cargo clippy -- -D warnings"
```

Proof jobs (Lean/Coq/Isabelle) are a first-class target — import the pack
into the proof rig (e.g. `lean-projects`) and set `typecheck_command` to
the elaboration command (e.g. `lake build`).

## Running it

```bash
# Confirm the formula compiles and the helpers resolve.
gc formula show translate

# Dispatch a translation from a seed bead.
gc sling <pool> <seed-bead> --on translate \
  --var target_lang=rust --var target_repo=/path/to/target-repo
```

## The `reimplement` formula

Import the pack in the target rig and attach the formula to a seed bead
naming the algorithm and target feature. The seed can narrow supported
inputs, device and workload scope, comparison margin, and deliverables.

```sh
gc sling <rig>/gasvillage.polecat <seed> --on reimplement \
  --var target_repo=/absolute/path/to/target-repo
```

The formula creates an owned candidate worktree from `base_branch`
(default `main`). The target repository must already be available locally.
`worker_target` and `review_worker_target` default to
`gasvillage.polecat` within the rig. Setup uses a bd-backed CLI and `jq`.
The executable gate requires Python 3.9 or later and Git.

Freeze the benchmark before optimizing. Pin the same algorithm, exact
reference version, fixtures, device identity, timing boundaries, and
inference method. Measure CPU against CPU and each accelerator against the
same physical accelerator. A prospective device or an unbuildable
reference can be recorded as unavailable. Candidate authors can read the
specification, external contract and reference timings for an independent
first implementation. The next stage audits reference internals to find
techniques worth trying. The optimization check allows four measured attempts.

### Implementation routes

After freezing the protocol, `reimplement` scopes the first candidate for a
single polecat, a parallel convoy, or one or more independently scoped
coordinator units. These routes all sling reviewed work. A solo polecat is a
one-member convoy, so it uses the same receipt and review checks as a parallel
convoy. When each unit needs its own mathematical scope, use
`scope-implement-integrate` as the child formula on a one-assignment convoy.
The final combined candidate is checked again before the reference audit or
benchmark runs.

### Protocol and receipts

The baseline step records `protocol.md`, raw baseline data, `protocol.json`,
and `protocol.sha256` in the run artifact directory. The Markdown freezes
the complete benchmark contract, including the pinned definitions of case
IDs, workloads, build settings, and how to compute the ratio interval. The
seal file contains only the hex SHA-256 digest of `protocol.json`.

```json
{
  "margin": 0.03,
  "cases": [
    {"id": "cpu-small", "availability": "ready", "device": "lab-host/cpu-0", "reference": "reference revision recorded in protocol.md"},
    {"id": "gpu-small", "availability": "unavailable"}
  ]
}
```

Each attempt commits the candidate before measurement and leaves that
worktree clean. It writes `attempt-N.json` and the supporting evidence in
the same artifact directory. All ready cases can be compared again on
review. A missing ready case is unmeasured. An unavailable case stays in
the plan and has no measurement row.

```json
{
  "candidate_commit": "<exact Git commit>",
  "protocol_sha256": "<value from protocol.sha256>",
  "correctness": "pass",
  "cases": [
    {
      "id": "cpu-small",
      "reference": "reference revision recorded in protocol.md",
      "reference_device": "lab-host/cpu-0",
      "candidate_device": "lab-host/cpu-0",
      "cost_ratio_interval": [0.96, 1.02]
    }
  ]
}
```

Use `pass`, `fail` or `unverified` for correctness. Ratio bounds
describe candidate cost divided by reference cost, using reciprocal
throughput for a higher-is-better metric. An upper bound at or below
`1 + margin` meets the performance target for that case. A lower bound
above it means the candidate is behind. Intervals overlapping the cutoff
are inconclusive.

`decision.json` binds the check to the exact candidate and records the
per-case and overall disposition. Passing correctness and meeting all
available comparison targets advances the workflow to independent review
and reporting. Unavailable comparisons remain inconclusive, including when
no reference is available. Reaching the attempt cap also advances and
preserves the attempted measurements. The gate computes the result from
the receipt and verifies that its pins match. Independent review checks that
the measurements and their reported uncertainty support the receipt.
Reviewers can classify their own receipt with:

```sh
formulas/lib/reimplement-gate.py grade <protocol.json> <protocol.sha256> <review.json> <candidate-commit>
```

The workflow also records reusable implemented and reference-only techniques,
including Trick Library IDs or pending entries, and an implementation
blueprint in `report.md`. Publish that Markdown through the local report
viewer where available. The report and exact-head review support the
project's normal decision on delivery. Failed or unverified correctness and
pending required independent review leave the source open for disposition.


## The `scope-implement-integrate` formula

The formula is callable on an assignment from any qualified coordinator in
the rig, including a mathcat.

```sh
gc sling <rig>/mathcats.mathcat <scope-seed> --on scope-implement-integrate \
  --var target_repo=/absolute/local/git/repo \
  --var test_command='cargo test --workspace'
```

Supply `test_command` through the rig or per invocation. Workers need Git and
Python 3.9+. Import the Gas Village convoy wrapper and its implementation and
review formulas into the same rig. The Git repository must be available at
the same absolute local path to the coordinator and leaf workers. `base_branch`
defaults to `main`, `push_remote` to `origin`, and `review_worker_target` to
`gasvillage.polecat`. A parent can pass an exact full `base_commit`. The helper
pins a private local base branch for the leaves. Workers only publish their
review branches.

The scoping step files same-rig implementation beads with stable unit IDs,
explicit file ownership, acceptance checks, and blocker edges. Put the work
beads in a dedicated owned convoy. Treat an epic as a planning container.
Several mathcat-led scopes can run in parallel when `reimplement` gives each
an independent interface and its own assignment convoy. Each such scope
delegates to a polecat implementation convoy.

The dispatcher saves a JSON plan and its path on the workflow root. Each
convoy ID must be distinct and target a worker in this rig. This example
shows the two kinds of launch available to `reimplement`. A
`scope-implement-integrate` plan uses the first kind.

```json
{
  "launches": [
    {"convoy": "rig-implementation", "formula": "mol-polecat-implement-convoy", "target": "rig/gasvillage.polecat"},
    {"convoy": "rig-scoped-unit", "formula": "scope-implement-integrate", "target": "rig/mathcats.mathcat"}
  ]
}
```

For worker instructions referring to the helper by its pack-relative path,
resolve it from the active workflow root:

```sh
step=$(gc hook current --id-only)
root=$(gc bd show "$step" --json | jq -er '.[0].metadata["gc.root_bead_id"]')
source=$(gc bd show "$root" --json | jq -er '.[0].metadata["gc.formula_source"]')
helper="$(dirname "$source")/lib/compose-work.py"
```

Store the plan under the city's `.gc/receipts/composition/<workflow-root>` so
it survives workflow finalization. The helper seals the plan and convoy
membership at dispatch and
recovers an already-launched workflow only when its pinned inputs and route
match. It makes the downstream integration bead depend on those exact
workflow roots before closing dispatch, allowing the dispatch worker to
release its seat.

On success the convoy wrapper's `gc.implementation_convoy.result.v1`
metadata must mark this convoy ready and cover every tracked member exactly
once, with the reviewed base, branch, commit and passing checks and review. Integration checks those branch tips again. A scoped
unit exposes `composition.result` on its closed passing root with
`base_commit`, `commit`, `branch`, `worktree`, `test_command`, and passing
`test_status`.
This local branch stays pinned for the caller. The integration step runs the
test command on the exact combined commit. Failed, missing, or stale child
results and Git conflicts block candidate adoption. A failing standalone
scope records an explicit terminal failure for its parent.

The tested commit is a handoff to the assigned coordinator. The project's
delivery policy governs merging into its current target. A coordinator with
merge authority must integrate against the current target branch and check
the exact result before publishing it.
