# PORT_PLAN

<!--
  Authored by the translate formula's plan-translation step, then read on every
  loop iteration alongside STYLE.md and PROGRESS.md. It is the dependency-ordered
  contract for the port: WHAT to translate, in WHAT order, WHAT must stay
  faithful, and HOW correctness is proven.

  This file is a SCRATCH working note — it is NOT part of the port and must not
  be committed to the target branch. Its durable copy lives on the root bead as
  translate.port_plan.
-->

## Target

<!-- language / kind (code|proof) / repo / branch, from the settled context. -->

- language:
- kind:
- repo:
- branch:

## Units (dependency-ordered)

<!-- Every unit to translate, ORDERED so each depends only on earlier ones.
     Give source location -> target location and any intra-plan dependency. -->

1.

## Fidelity contract

<!-- What must correspond to the source and MUST NOT drift.
     code:  the public API / signatures to preserve verbatim.
     proof: the theorem statements to preserve verbatim — no weakening, no
            extra hypotheses; a weaker statement that typechecks FAILS. -->

-

## Test strategy (differential / instantiation)

<!-- How each unit's correctness is proven and persisted as real target tests.
     code:  differential execution — representative + edge inputs (empty, 0,
            negative, overflow, off-by-one); how the unit is invoked
            (entry_point or a wrapper); where the suite is committed.
     proof: instantiation at concrete/edge cases, #eval/decide of computable
            content, committed example/#guard check-lemmas that must elaborate;
            where the source is executable, the differential comparison too. -->

-

## Source tests

<!-- Whether the SOURCE ships tests (drives the gate's ported-tests rung), and
     how they are ported. -->

- has_tests:
- porting:
