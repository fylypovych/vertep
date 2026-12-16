# CI selectivity acceptance (#611)

## Local regression

Run `python -m pytest -q tests/test_ci_selective_jobs.py`. The test uses disposable
Git histories and the live workflow's impact-to-output code, then checks all
selective CI jobs. It covers both push (previous SHA versus new SHA) and PR
(base SHA versus a synthetic merge SHA), the unconditional criterion report
when producers are skipped, and the intentional full-suite dispatch override.
This is local evidence only; it does not exercise GitHub event delivery,
expression evaluation, or workflow conclusions.

## Hosted evidence still required

On an owner-approved disposable branch/PR, use one minimal change per case,
independently based on the same baseline. Do not mix in version, workflow,
other CI-impacting paths, or any CI-suppression token such as `[skip ci]`.
Use a small nonfunctional edit in an existing source file; do not land probe
commits on main. The table gives the expected **selective jobs**, in addition
to `changes` and `criterion-390-report`.

| Changed path only | Expected selected jobs |
| --- | --- |
| `docs/testing.md` | None; all selective jobs must report `skipped`. |
| `web-v2/src/app/mc/mc-nav-rail.component.ts` | `local-contracts`, `web-ui-tests`, `fleet-persistence-runtime-acceptance`; no `runtime-identity`, fleet rollout or fleet cancel. |
| `modules/backup/manifest.yaml` | `local-contracts`, `postgres-backfill`, three fleet jobs, two bootstrap jobs. |
| `core/models.py` | All selective jobs, including runtime identity, local contracts, and fleet cancel. |

Use the docs-only, UI-only and CORE cases on both push and PR; the backup case
also qualifies the narrower deployment dependency. Record a hosted run URL,
attempt, event, base and compared SHA, changed paths from the `changes` log,
and every job's literal conclusion. A selected job must finish successfully;
a missing workflow or missing job is not evidence that a job was skipped.
For PRs record both the PR head and the actual checked-out merge SHA (see
the checkout/changes logs); they are not interchangeable. The expected
`criterion-390-report` for docs-only still succeeds, but cannot claim PASS
for tests that did not run.

Read-only collection after approved runs:

```sh
gh run view "$CI_RUN_ID" --json url,event,attempt,headSha,status,conclusion,jobs
gh run view "$CI_RUN_ID" --job "$CHANGES_JOB_ID" --log
```

## Release gate is separate

Use the full intended release commit SHA, not a PR merge probe or adjacent
version. `scripts/release.py` requires the latest `CI` and `Browser E2E`
workflow runs for that exact SHA to conclude `success`. Record their URLs and
full head SHAs:

```sh
gh run list --commit "$RELEASE_SHA" --limit 100 \
  --json workflowName,status,conclusion,headSha,url,event,databaseId
```

An authorized `workflow_dispatch` is eligible as exact-SHA release-gate
evidence, but bypasses selectivity and cannot serve as push/PR evidence.
A locally passing regression test, a skip-token commit with no runs, or
successful runs on another SHA do not satisfy the hosted release gate.
