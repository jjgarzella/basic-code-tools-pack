#!/usr/bin/env bash
# Acceptance-gate check-glue for the `translate` ralph formula.
#
# This IS the graph.v2 `[steps.check]` exec check. The controller runs it after
# each loop-body iteration closes, with cwd set to the target work_dir. It walks
# a RUNG LADDER and maps the result to a ralph check exit code:
#
#   exit 0 = TERMINATE the loop. Two distinct terminals, told apart by the
#            `translate.loop_outcome` stamp this script writes on the root bead:
#              • converged           — every applicable rung green (clean pass)
#              • blocked-needs-human — a body `blocked` verdict, or the
#                                      no-progress detector tripped (4 stalls)
#   exit 1 = ITERATE (rungs still red; spawn a fresh polecat for the next
#            attempt, bounded by the formula's literal max_attempts).
#
# The ralph runtime treats exit 0 as GatePass (stop) and every non-zero exit as
# GateFail (iterate to the cap). There is no third "stop-and-fail" exit, so the
# no-progress / blocked early-terminal is realized the same way the review
# family does it: exit 0 to STOP, while stamping loop_outcome on the root so the
# formula's finalize/terminal step can branch green vs blocked. On the plain
# max_attempts cap the runtime itself closes the control bead gc.outcome=fail;
# this script stamps `capped-fail` + fires the notify on that transition too, so
# finalize sees a uniform terminal signal.
#
# ---------------------------------------------------------------------------
# THE RUNG LADDER
# ---------------------------------------------------------------------------
# Deterministic rungs run IN THIS SCRIPT (cwd = work_dir). Judgment rungs are
# decided by the loop BODY and consumed here as a per-attempt verdict on the
# root bead (mirrors mol-review-loop's review.verdict pattern).
#
#   1. Checker accepts        (deterministic, ALWAYS): the target compiles /
#      the proof elaborates with zero errors, no `sorry`/`admit`/stub tokens on
#      the changed lines, and — when an axiom command is configured — no new
#      axioms beyond the source.
#   2. Ported tests pass      (deterministic, only when the source had tests):
#      the target test suite runs green.
#   3. Differential / instantiation tests
#      (SPLIT): the persisted target tests running green is deterministic and
#      covered by rung 2's test command; whether the body AUTHORED adequate
#      differential/instantiation tests is a judgment rung → verdict.
#   4. Fidelity guard         (judgment): target signature/statement corresponds
#      to the source, no weakening / extra hypotheses → verdict.
#   5. Style                  (deterministic, only when configured): a
#      configured formatter (check mode) and/or linter runs clean. Qualitative
#      idiom is body guidance, NOT gated here.
#
# Convergence = every APPLICABLE deterministic rung is green AND the body's
# judgment verdict for THIS attempt is `pass`.
#
# ---------------------------------------------------------------------------
# METADATA CONTRACT (all keys on the root bead, resolved GC_BEAD_ID ->
# metadata["gc.root_bead_id"]). Written by sibling steps; read here.
# ---------------------------------------------------------------------------
# Config — stamped by workspace-setup:
#   translate.target_kind        code|proof                    (default: code)
#   translate.build_command      build/compile command         (optional)
#   translate.typecheck_command  compile / proof-elaboration    (optional; for
#                                proofs this is the elaboration cmd, e.g.
#                                `lake build`). Rung 1 runs typecheck_command if
#                                set, else build_command.
#   translate.test_command       run the target test suite      (optional)
#   translate.lint_command       linter                         (optional)
#   translate.format_command     formatter in CHECK mode        (optional)
#   translate.axiom_command      exits 0 iff no new axioms      (optional)
#   translate.has_tests          "true" => rung 2 applies       (default: false)
#   translate.base_branch        branch the change is measured
#                                against, for the changed-line scan (default: main)
#   translate.forbidden_pattern  ERE of banned tokens on changed lines
#                                (optional; a sane default is used)
#   translate.notify_target      terminal-transition nudge target
#                                (optional; empty => gasvillage.mayor)
#
# Judgment verdict — written by the loop BODY, per attempt:
#   translate.verdict            pass | iterate | blocked
#   translate.verdict_attempt    the attempt N this verdict is for; a verdict is
#                                only honored when it equals the current attempt
#                                (stale prior-attempt verdicts are ignored).
#
# No-progress + terminal state — owned by THIS script:
#   translate.fail_metric        integer count of failed rungs, last attempt
#   translate.stall_count        consecutive no-reduction attempts
#   translate.last_signature     last gate-failure signature (diagnostic)
#   translate.loop_outcome       converged | blocked-needs-human | capped-fail
#   translate.blocked_reason     why the loop stopped early (blocked path)
#   translate.last_gate_output   truncated failing rung output (diagnostic)
#
# Env (from convergence.ConditionEnv): GC_BEAD_ID (ralph attempt/subject bead),
# GC_ITERATION (attempt number), GC_MAX_ITERATIONS, GC_WORK_DIR, GC_CITY, and
# the BEADS/Dolt vars so bare `bd` works. bd, gc, and jq are on PATH.
set -uo pipefail

# --- constants --------------------------------------------------------------
STALL_LIMIT=4                     # consecutive no-reduction attempts -> blocked
DEFAULT_MAX_ATTEMPTS=30           # matches the formula's literal max_attempts
GATE_OUTPUT_CAP=4000              # bytes of failing output persisted on terminal
# Banned tokens on changed lines: unfinished proofs (sorry/admit/sorryAx) and
# common code stubs. Overridable via translate.forbidden_pattern.
DEFAULT_FORBIDDEN='\bsorry\b|\badmit\b|\bsorryAx\b|unimplemented!\(|todo!\(|panic\(([^)]*)"?not[[:space:]]+implemented|TODO:[[:space:]]*implement'

# --- PATH normalization -----------------------------------------------------
# The gate runs rung commands via `bash -c`, but the controller may invoke it
# with a minimal PATH that lacks the user's tool managers (juliaup, rustup,
# pyenv, ...). A bare `julia`/`cargo`/... in a rung command then dies with
# "command not found" (exit 127) even though it resolves fine in the user's
# shell — which silently reds every rung. Recover the login shell's PATH (it
# sources the user's profile) and prepend it, so rung commands see the same
# tools the user does. Best-effort: an unavailable login shell never fails us,
# and the gate's own bd/gc/jq stay reachable via the appended original PATH.
LOGIN_PATH=$(bash -lc 'printf %s "$PATH"' 2>/dev/null || true)
if [ -n "$LOGIN_PATH" ] && [ "$LOGIN_PATH" != "$PATH" ]; then
  PATH="$LOGIN_PATH:$PATH"
  export PATH
fi

# --- helpers ----------------------------------------------------------------
# Strip any non-JSON prefix (e.g. bd's "warning: ..." on stdout) so jq parses.
json_payload() { awk 'found || /^[[:space:]]*[[{]/{ found=1; print }'; }

# Read a single metadata key off a bead, tolerating store lag with a short
# retry. Echoes the value ("" if absent). Never fails the caller.
bead_meta() {
  local id="$1" key="$2" out val i=0
  while [ "$i" -lt 5 ]; do
    out=$(bd show "$id" --json 2>/dev/null | json_payload)
    if [ -n "$out" ]; then
      val=$(printf '%s\n' "$out" |
        jq -r --arg k "$key" 'if type=="array" then .[0] else . end
                              | .metadata[$k] // ""' 2>/dev/null)
      printf '%s' "$val"
      return 0
    fi
    i=$((i + 1))
    sleep 0.2
  done
  printf ''
}

# Best-effort metadata write; a stamp failure never changes control flow.
stamp() { bd update "$1" --set-metadata "$2=$3" >/dev/null 2>&1 || true; }

log() { printf '%s\n' "$*" >&2; }

# --- resolve the ralph subject bead, its attempt, and the root --------------
BEAD_ID="${GC_BEAD_ID:-}"
if [ -z "$BEAD_ID" ]; then
  log "ERROR: GC_BEAD_ID not set"
  exit 1
fi

ATTEMPT="${GC_ITERATION:-}"
ROOT=""
i=0
while [ "$i" -lt 5 ]; do
  BJSON=$(bd show "$BEAD_ID" --json 2>/dev/null | json_payload)
  if [ -n "$BJSON" ]; then
    [ -z "$ATTEMPT" ] && ATTEMPT=$(printf '%s\n' "$BJSON" |
      jq -r 'if type=="array" then .[0] else . end | .metadata["gc.attempt"] // ""')
    ROOT=$(printf '%s\n' "$BJSON" |
      jq -r 'if type=="array" then .[0] else . end | .metadata["gc.root_bead_id"] // ""')
    [ -n "$ATTEMPT" ] && [ -n "$ROOT" ] && break
  fi
  i=$((i + 1))
  sleep 0.2
done
# A ralph subject bead may itself be the root (no gc.root_bead_id); fall back.
[ -z "$ROOT" ] && ROOT="$BEAD_ID"
[ -z "$ATTEMPT" ] && ATTEMPT="1"

# --- resolve max_attempts for the cap-notify (env first, then control bead) --
MAX_ATTEMPTS="${GC_MAX_ITERATIONS:-}"
# Treat a non-positive value (e.g. a stray GC_MAX_ITERATIONS=0 handed in by the
# runtime) as UNSET: a 0/negative cap would fail-terminal the loop on attempt 1.
# Fall back to the ralph bead's gc.max_attempts, then to the literal default.
case "$MAX_ATTEMPTS" in
  ''|*[!0-9]*|0)
    MAX_ATTEMPTS=$(bd list --all --json --limit=0 2>/dev/null | json_payload |
      jq -r --arg root "$ROOT" '
        [ .[] | select(.metadata["gc.root_bead_id"] == $root)
              | select(.metadata["gc.kind"] == "ralph")
              | .metadata["gc.max_attempts"] // empty ] | (.[0] // "")
      ' 2>/dev/null)
    ;;
esac
case "$MAX_ATTEMPTS" in
  ''|*[!0-9]*|0) MAX_ATTEMPTS="$DEFAULT_MAX_ATTEMPTS" ;;
esac
# Final floor: any residual non-positive/degenerate cap (00, -1, ...) is invalid
# for a loop and must not fail-terminal attempt 1; fall back to the default.
if ! [ "$MAX_ATTEMPTS" -ge 1 ] 2>/dev/null; then
  MAX_ATTEMPTS="$DEFAULT_MAX_ATTEMPTS"
fi

# --- load config off the root ------------------------------------------------
TARGET_KIND=$(bead_meta "$ROOT" "translate.target_kind"); [ -n "$TARGET_KIND" ] || TARGET_KIND="code"
BUILD_CMD=$(bead_meta "$ROOT" "translate.build_command")
TYPECHECK_CMD=$(bead_meta "$ROOT" "translate.typecheck_command")
TEST_CMD=$(bead_meta "$ROOT" "translate.test_command")
LINT_CMD=$(bead_meta "$ROOT" "translate.lint_command")
FORMAT_CMD=$(bead_meta "$ROOT" "translate.format_command")
AXIOM_CMD=$(bead_meta "$ROOT" "translate.axiom_command")
HAS_TESTS=$(bead_meta "$ROOT" "translate.has_tests")
BASE_BRANCH=$(bead_meta "$ROOT" "translate.base_branch"); [ -n "$BASE_BRANCH" ] || BASE_BRANCH="main"
FORBIDDEN=$(bead_meta "$ROOT" "translate.forbidden_pattern"); [ -n "$FORBIDDEN" ] || FORBIDDEN="$DEFAULT_FORBIDDEN"
NOTIFY_TARGET=$(bead_meta "$ROOT" "translate.notify_target"); [ -n "$NOTIFY_TARGET" ] || NOTIFY_TARGET="gasvillage.mayor"

# The elaboration/compile command for rung 1: prefer the explicit typecheck
# command (proofs: e.g. `lake build`), else the build command.
CHECK_CMD="$TYPECHECK_CMD"; [ -n "$CHECK_CMD" ] || CHECK_CMD="$BUILD_CMD"

# --- terminal-transition notify (best-effort; never changes the exit) --------
notify_terminal() {
  local outcome="$1" detail="${2:-}"
  [ -n "$NOTIFY_TARGET" ] || return 0
  gc session nudge "$NOTIFY_TARGET" \
    "translate $outcome: root=$ROOT attempt=$ATTEMPT/${MAX_ATTEMPTS}${detail:+ ($detail)}" \
    >/dev/null 2>&1 || true
}

# --- rung runner: run a shell command, capture combined output, report -------
# Appends any output to $GATE_LOG. Sets RUNG_OUT to this rung's output. Returns
# the command's exit code. An empty/unset command means the rung is SKIPPED and
# the caller must not invoke this.
GATE_LOG=$(mktemp)
trap 'rm -f "$GATE_LOG"' EXIT
RUNG_OUT=""
run_rung() {
  local name="$1" cmd="$2" rc tmp
  tmp=$(mktemp)
  log "rung[$name]: $cmd"
  bash -c "$cmd" >"$tmp" 2>&1
  rc=$?
  RUNG_OUT=$(cat "$tmp")
  {
    printf '### rung[%s] (exit %s): %s\n' "$name" "$rc" "$cmd"
    cat "$tmp"
    printf '\n'
  } >>"$GATE_LOG"
  rm -f "$tmp"
  return "$rc"
}

# --- scan changed lines for banned tokens (unfinished proofs / stubs) --------
# Deterministic companion to rung 1: a Lean `sorry` compiles with only a
# warning, so the exit code alone is not enough. Returns 0 = clean, 1 = a
# forbidden token was introduced (or the elaboration output itself flags sorry).
forbidden_scan() {
  local added found=0 files
  # Prefer the added lines of the branch diff; fall back to changed-file
  # contents, then skip (clean) if neither is resolvable.
  added=$(git diff "${BASE_BRANCH}...HEAD" 2>/dev/null | grep '^+' | grep -v '^+++' || true)
  if [ -z "$added" ]; then
    added=$(git diff "$BASE_BRANCH" 2>/dev/null | grep '^+' | grep -v '^+++' || true)
  fi
  if [ -z "$added" ]; then
    files=$(git diff --name-only "$BASE_BRANCH" 2>/dev/null || true)
    if [ -n "$files" ]; then
      added=$(printf '%s\n' "$files" | while IFS= read -r f; do
        [ -f "$f" ] && sed 's/^/+/' "$f"; done)
    fi
  fi
  if [ -z "$added" ]; then
    log "rung[checker]: no diff against $BASE_BRANCH resolvable; token scan skipped"
    return 0
  fi
  if printf '%s\n' "$added" | grep -Eq "$FORBIDDEN"; then
    found=1
    {
      printf '### rung[checker] forbidden token on changed lines:\n'
      printf '%s\n' "$added" | grep -En "$FORBIDDEN" | head -20
      printf '\n'
    } >>"$GATE_LOG"
  fi
  return "$found"
}

# ---------------------------------------------------------------------------
# WALK THE DETERMINISTIC RUNGS
# ---------------------------------------------------------------------------
# fail_metric counts red rungs; the signature records which. Both feed the
# no-progress detector. A rung with no configured command is SKIPPED (empty =
# not applicable), never counted red.
declare -a SIG_PARTS=()
FAIL_METRIC=0
det_fail() { FAIL_METRIC=$((FAIL_METRIC + 1)); SIG_PARTS+=("$1"); }

# Rung 1 — checker accepts (ALWAYS applicable).
if [ -n "$CHECK_CMD" ]; then
  if ! run_rung "checker" "$CHECK_CMD"; then
    det_fail "checker"
  elif printf '%s\n' "$RUNG_OUT" | grep -Eiq "uses '?sorry'?|sorryAx|declaration uses 'sorry'"; then
    log "rung[checker]: elaboration succeeded but output flags sorry"
    det_fail "checker-sorry"
  elif ! forbidden_scan; then
    det_fail "forbidden-token"
  fi
else
  # Rung 1 is mandatory; with nothing to run we cannot certify acceptance.
  log "rung[checker]: no build/typecheck command configured — cannot certify; iterating"
  det_fail "checker-unconfigured"
fi

# Rung 1b — no new axioms (only when an axiom command is configured).
if [ -n "$AXIOM_CMD" ]; then
  run_rung "axioms" "$AXIOM_CMD" || det_fail "axioms"
fi

# Rung 2 — ported tests pass (only when the source had tests AND a command exists).
if [ "$HAS_TESTS" = "true" ] && [ -n "$TEST_CMD" ]; then
  run_rung "tests" "$TEST_CMD" || det_fail "tests"
elif [ -n "$TEST_CMD" ]; then
  # Rung 3's persisted differential/instantiation tests live in the same suite;
  # run it whenever a command exists so those committed tests are exercised.
  run_rung "tests" "$TEST_CMD" || det_fail "tests"
fi

# Rung 5 — style (only when configured).
if [ -n "$FORMAT_CMD" ]; then
  run_rung "format" "$FORMAT_CMD" || det_fail "format"
fi
if [ -n "$LINT_CMD" ]; then
  run_rung "lint" "$LINT_CMD" || det_fail "lint"
fi

# ---------------------------------------------------------------------------
# CONSUME THE JUDGMENT VERDICT (rungs 3-adequacy + 4-fidelity) for THIS attempt
# ---------------------------------------------------------------------------
# The loop body writes translate.verdict + translate.verdict_attempt on the
# root. Two-read stable sample so a slow Dolt write can't be acted on stale;
# only a verdict tagged with the CURRENT attempt is honored.
read_verdict() {
  local out v a
  out=$(bd show "$ROOT" --json 2>/dev/null | json_payload) || return 0
  [ -n "$out" ] || return 0
  v=$(printf '%s\n' "$out" | jq -r 'if type=="array" then .[0] else . end
                                    | .metadata["translate.verdict"] // ""' 2>/dev/null)
  a=$(printf '%s\n' "$out" | jq -r 'if type=="array" then .[0] else . end
                                    | .metadata["translate.verdict_attempt"] // ""' 2>/dev/null)
  [ "$a" = "$ATTEMPT" ] && printf '%s' "$v"
}
prev=""; VERDICT=""; i=0
while [ "$i" -lt 10 ]; do
  VERDICT=$(read_verdict) || VERDICT=""
  [ -n "$VERDICT" ] && [ "$VERDICT" = "$prev" ] && break
  prev="$VERDICT"; i=$((i + 1)); sleep 0.2
done

# The verdict gates convergence and can force an early blocked terminal.
VERDICT_PASS=0
case "$VERDICT" in
  pass|done|approved) VERDICT_PASS=1 ;;
  blocked)            : ;;   # handled as an early terminal below
  *)                  SIG_PARTS+=("verdict:${VERDICT:-none}") ;;  # missing/iterate
esac
[ "$VERDICT_PASS" -eq 1 ] || FAIL_METRIC=$((FAIL_METRIC + 1))

SIGNATURE=$(printf '%s|' "${SIG_PARTS[@]:-}")

# ---------------------------------------------------------------------------
# DECIDE THE OUTCOME
# ---------------------------------------------------------------------------

# CONVERGED: every applicable deterministic rung green AND a passing verdict.
if [ "$FAIL_METRIC" -eq 0 ] && [ "$VERDICT_PASS" -eq 1 ]; then
  stamp "$ROOT" "translate.loop_outcome" "converged"
  stamp "$ROOT" "translate.stall_count" "0"
  log "CONVERGED: all applicable rungs green + verdict=pass (attempt $ATTEMPT)"
  notify_terminal "converged"
  exit 0
fi

# Persist a truncated view of what failed for diagnosis on any non-converged run.
GATE_TAIL=$(head -c "$GATE_OUTPUT_CAP" "$GATE_LOG")

# BODY-DECLARED BLOCKED: the loop body judged the work stuck (e.g. an
# unweakenable fidelity conflict). Early terminal, do not spin to the cap.
if [ "$VERDICT" = "blocked" ]; then
  stamp "$ROOT" "translate.loop_outcome" "blocked-needs-human"
  stamp "$ROOT" "translate.blocked_reason" "body verdict=blocked (attempt $ATTEMPT)"
  stamp "$ROOT" "translate.last_signature" "$SIGNATURE"
  stamp "$ROOT" "translate.last_gate_output" "$GATE_TAIL"
  log "BLOCKED (body verdict): early terminal at attempt $ATTEMPT"
  notify_terminal "blocked-needs-human" "body verdict"
  exit 0
fi

# --- no-progress detector ---------------------------------------------------
# Compare this attempt's failing-rung count to the last recorded. No reduction
# => increment the stall counter; a reduction resets it. STALL_LIMIT consecutive
# no-reduction attempts => blocked early terminal.
PREV_METRIC=$(bead_meta "$ROOT" "translate.fail_metric")
PREV_STALL=$(bead_meta "$ROOT" "translate.stall_count")
case "$PREV_METRIC" in ''|*[!0-9]*) PREV_METRIC="" ;; esac
case "$PREV_STALL"  in ''|*[!0-9]*) PREV_STALL=0 ;; esac

if [ -z "$PREV_METRIC" ]; then
  STALL=0                                   # first failing attempt: baseline
elif [ "$FAIL_METRIC" -lt "$PREV_METRIC" ]; then
  STALL=0                                   # made progress: reset
else
  STALL=$((PREV_STALL + 1))                 # no reduction
fi

stamp "$ROOT" "translate.fail_metric" "$FAIL_METRIC"
stamp "$ROOT" "translate.stall_count" "$STALL"
stamp "$ROOT" "translate.last_signature" "$SIGNATURE"

if [ "$STALL" -ge "$STALL_LIMIT" ]; then
  stamp "$ROOT" "translate.loop_outcome" "blocked-needs-human"
  stamp "$ROOT" "translate.blocked_reason" \
    "no progress: $STALL attempts with no reduction (metric=$FAIL_METRIC, sig=$SIGNATURE)"
  stamp "$ROOT" "translate.last_gate_output" "$GATE_TAIL"
  log "BLOCKED (no progress): $STALL stalls at metric=$FAIL_METRIC -> early terminal"
  notify_terminal "blocked-needs-human" "no progress ($STALL stalls)"
  exit 0
fi

# --- cap transition ---------------------------------------------------------
# At the literal max_attempts the runtime will close the control bead
# gc.outcome=fail after this non-zero exit. Stamp + notify so finalize sees a
# uniform terminal signal.
if [ "$ATTEMPT" -ge "$MAX_ATTEMPTS" ] 2>/dev/null; then
  stamp "$ROOT" "translate.loop_outcome" "capped-fail"
  stamp "$ROOT" "translate.blocked_reason" "reached max_attempts=$MAX_ATTEMPTS (metric=$FAIL_METRIC)"
  stamp "$ROOT" "translate.last_gate_output" "$GATE_TAIL"
  log "CAPPED: attempt $ATTEMPT >= max_attempts $MAX_ATTEMPTS -> fail terminal"
  notify_terminal "capped-fail" "metric=$FAIL_METRIC"
fi

log "ITERATE: attempt $ATTEMPT, fail_metric=$FAIL_METRIC, stall=$STALL, sig=$SIGNATURE"
exit 1
