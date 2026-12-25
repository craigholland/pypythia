# Engineering in PyPythia

Build the public Windows research platform. Read [README](README.md) for setup,
runtime controls, directories and checks. Keep this checkout independently
buildable with the optional provider disabled. Never add a dependency on a
private checkout, account, package, credential or external coordination service.

## Responsibility and review

- The Product Owner sets scope, priorities and significant architecture, and owns
  acceptance, merges and releases. Escalate material dependency or infrastructure
  changes, disclosure risks, irreversible operations and unresolved disagreements
  with options, consequences and a recommendation.
- The Lead Engineer owns design within approved scope, public contracts, sequencing
  and integration. Open a GitHub issue for the initiative. Use linked sub-issues
  for independently reviewable assignments. Identify owner, objective, scope,
  exclusions, prerequisites, interfaces, expected tests, acceptance criteria and
  branch before marking work ready. Confirm a handoff was received separately
  from assigning an issue.
- The Implementation Engineer takes a ready issue, raises blockers on it and
  implements within its boundaries. Include tests and update the relevant runbook
  or contract in the same change. Report evidence, limitations and remaining work
  on the PR. Never infer approval for a scope change.
- For routine work, branch from and target the tip of `development`. Cite the
  issue and list reproducible checks. The Lead independently reviews assigned
  work against the diff and criteria, reproduces critical checks and distinguishes
  required corrections from suggestions. Recheck fixes at the new commit. Seek
  independent review of Lead-authored work. Record the recommendation for the
  Owner.

## Releases and hotfixes

The Product Owner authorizes releases and hotfixes and retains authority to
merge and tag unless the Owner explicitly delegates those actions.

- **Release.** Merge `development` into `main` through a reviewed PR. Create an
  annotated `X.Y.Z` tag on the resulting commit on `main`. If the release adds
  only the merge commit, do not merge `main` back into `development`.
- **Hotfix.** Create `hotfix/<next-patch-version>` from the affected release
  commit on `main`. Merge the fix into `main` through a reviewed PR and place
  a new annotated `X.Y.Z` patch tag on the resulting commit. Then bring the
  fix into `development` through a separate reviewed PR.

Consumers pin a release by recording the full 40-character commit SHA that
the annotated tag resolves to. Never use the tag name, tag object ID or tree
ID as the pin. Different commits can have identical trees.

For `0.1.0`, the read-only command `git rev-parse '0.1.0^{commit}'` returns
`d2cffdb716b1b1d032807e49e0d5adf2305f5025`.

## Architecture adoption for 0.2.1 onward

The Owner selected the [Craig Architecture core profile](https://github.com/craigholland/craig_architecture/blob/0023875520c0e6d5cbdbbf2906822b6b112c2340/profiles/core.json)
(unreleased, U01-U10 and applicable C01-C07) and
`craig-architecture-docs-authoritative-canon-supplements-python-implementation-standard`
at `0023875520c0e6d5cbdbbf2906822b6b112c2340`. Lead owns interpretation and
review across the active platform. Apply typed frontend guidance at the native
boundary. Design references and generated code are outside authored source.
The Owner deferred `__ai__.md` (U07). Keep that gap open without substitutes
or a full conformance claim. Verify behavior and ownership beyond static checks.

Use absolute imports throughout backend, tools and tests. Write Google-style
production docstrings explaining effects and failure guarantees. Keep native
meaning in `backend/domain`, application exceptions in `domain/errors.py` and
consumed Protocols in `research_engine/contracts.py`. Inject adapters at
startup. Delivery maps wire values. Workers and adapters own process and
storage mechanics. Only private execution state stays with its implementation.

Treat an authenticated session as a temporary grant. Preserve each request's
binding to its input, executor and dataset across launches. PostgreSQL decides
the durable winner before reply. Reconcile uncertain replies by ID. Derive
health from current observations and retain committed versions across activation.

## Implementation boundaries

- Keep research policy free of Windows, RPC and database imports. Compose adapters
  in `backend/`. Keep credentials in the native layer. Both clients use the Rust
  client library. Never embed a second scheduler or compute trading results in UI code.
- Change shared schemas in [pypythia-grpc](https://github.com/craigholland/pypythia-grpc)
  first. Preserve field numbers, import paths and wire compatibility. Adopt only
  an approved release. Verify its annotated commit and wheel SHA-256, then
  update the exact version and URL in `pyproject.toml`, `uv.lock` and the
  [release evidence](README.md#shared-contract-package) together. Derive the
  file hashes in `tools/contract-release.json` from the verified wheel bytes
  under `pythia_api/`, using paths relative to that directory. Check both a
  clean release install and a fresh cache-only build. Report any behavior change.
  Keep `contracts/` ignored. Do not regenerate Python bindings here. Exclude generated
  bindings, binaries, runtime files, local paths, planning material, real market data,
  secrets and proprietary details from code, logs, issues and PRs.
- Keep compatibility checks in the shared Rust client before each mutation.
  Bind mutations to the authenticated launch. Status is read-only. Preserve
  launch-specific stop intent and use both runtime locks for stale-state repair.
  Exercise recovery with controlled clocks and disposable Windows processes.
- Save immutable submission inputs and ID before the first submission RPC. Test lost replies,
  restarted clients, retries and conflicting requests. Version datasets and record
  parameters, seeds and numerical policy for future experiments. Use synthetic
  fixtures, stable ordering and explicit tolerances. Distinguish diagnostic checks
  from research acceptance.
- Use `pwsh -NoProfile -File .\tools\check.ps1` for the locked build, Ruff, mypy,
  ESLint, Prettier, Vitest, rustfmt, Clippy, Cargo and pytest. Verify the committed
  revision locally before submitting or updating a PR. Report the tested SHA,
  command, result and skips. Repeat on each new revision. No GitHub Actions or
  hosted runners. Add `-Offline` for cached dependencies. Run `-Live` for changes
  to lifecycle, storage or transport. Report untested hardware explicitly. Add
  benchmarks separately when needed. Keep operational instructions in the README,
  focused guides in `docs/` when useful, and assignments in GitHub.
