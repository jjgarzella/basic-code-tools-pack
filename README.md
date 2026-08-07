# basic-code-tools

A Gas City **formula pack** of general-purpose code tooling — reusable
coding workflows that rigs can import.

Its first formula, `translate`, ports code and proofs from a source
language/version to a target one under a **ralph loop** (persistent state
in beads + git, fresh worker context per iteration). Executable code and
machine-checked proofs travel the same loop — Curry–Howard: a proof
elaborating and a program compiling are the same event.

The pack defines no agents or named sessions. Import it alongside a
role-providing pack (like `gasvillage`).

## Layout

```
pack.toml                        # pack manifest (schema = 2)
README.md                        # this file
formulas/translate.toml          # the translate formula (graph.v2)
formulas/lib/translate-gate.sh   # the acceptance-gate check-glue ([steps.check])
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
