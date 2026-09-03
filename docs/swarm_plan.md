# AVUI swarm plan

The detailed parallel-development launch pack is maintained in the external
repository used for AVUI planning materials:

- current clean planning worktree:
  `/av/data/repos/av_repos_docs_avui_swarm/avui/swarm/`
- repository path: `avui/swarm/` in `araray/av_repos_docs`
- initial complete pack commit: `9fc6d7a`
- start with `README.md`, then `00-current-state.md`,
  `01-execution-model.md`, and the selected file under `batches/`

The pack freezes source baseline `33c8c9d`, inventories all known remaining
product/evidence/decision gaps, defines eight ordered batches with internally
parallel task cards, reserves shared-file ownership, and requires an integration
and full local verification pass after every batch.

Owner instruction: do not work on CI/workflow configuration. Local tests,
package/install checks, conformance runners, fixtures and evidence records stay
in scope; hosted/CI execution is recorded separately as deferred.
