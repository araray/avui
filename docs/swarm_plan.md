# AVUI swarm plan

The detailed parallel-development launch pack lives in the external
repository used for AVUI planning materials. The B00–B07 program it
planned is integrated; the pack is now historical:

- repository path: `avui/archive/swarm/` in `araray/av_repos_docs`
  (moved from `avui/swarm/` on 2026-12-06; see
  `/av/data/repos/docs/avui/README.md` for the current/historical index)
- frozen planning worktree at the initial pack commit `9fc6d7a`:
  `/av/data/repos/av_repos_docs_avui_swarm/avui/swarm/`
- start with `README.md`, then `00-current-state.md`,
  `01-execution-model.md`, and the selected file under `batches/`

The pack freezes source baseline `33c8c9d`, inventories all known remaining
product/evidence/decision gaps, defines eight ordered batches with internally
parallel task cards, reserves shared-file ownership, and requires an integration
and full local verification pass after every batch.

Owner instruction: do not work on CI/workflow configuration. Local tests,
package/install checks, conformance runners, fixtures and evidence records stay
in scope; hosted/CI execution is recorded separately as deferred.
