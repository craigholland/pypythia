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
- Start a topic branch at current `development`. Target `development`, cite the
  issue and list reproducible checks. The Lead independently reviews assigned
  work against the diff and criteria, reproduces critical checks and distinguishes
  required corrections from suggestions. Recheck fixes at the new commit. Seek
  independent review of Lead-authored work. Record the recommendation for the
  Owner. Only authorized releases promote `development` to `main` and tag there.

## Implementation boundaries

- Keep research policy free of Windows, RPC and database imports. Compose adapters
  in `backend/`. Keep credentials in the native layer. Both clients use the Rust
  client library. Never embed a second scheduler or compute trading results in UI code.
- Change the versioned schema first. Preserve field numbers and wire compatibility.
  Regenerate bindings locally. Commit manifests and locks together. Exclude generated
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
