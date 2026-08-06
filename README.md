# basic-code-tools

A Gas City **formula pack** of general-purpose code tooling — reusable
coding workflows that rigs can import.

Its first formula, `translate`, ports code and proofs from a source
language/version to a target one under a ralph loop (persistent state in
beads + git, fresh worker context per iteration). It handles both
executable code and proof assistants (e.g. Lean) under one unified loop.

The pack defines no agents or named sessions. Import it alongside a
role-providing pack (like `gasvillage`).

## Layout

```
pack.toml              # pack manifest
README.md              # this file
formulas/              # formula definitions (.toml)
formulas/lib/          # helper scripts used by formulas (check-glue, ...)
assets/                # skeleton templates and static assets
```

## Using it in a rig

Add an import to the rig in `city.toml`:

```toml
[[rigs]]
name = "my-rig"
[rigs.imports.gasvillage]
source = "packs/gasvillage"
[rigs.imports.basic-code-tools]
source = "packs/basic-code-tools"
```

Then dispatch a formula from the pack, e.g. `gc sling <pool> <bead> --on translate`.
