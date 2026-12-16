# Production Task Board (#616)

This board is a CORE projection of Job and fresh Worker heartbeat, not another
task database. Its scope is Production; neither LAB nor Research accepts jobs
through this screen. The five lanes use the unique enum map in
`core/api/production_board.py` (36 current states: planned 12, active 8, decision
10, terminal 2, failed 4). Unrecognized future states do not count in a lane.

- The initial read-only design remains the shape of the data endpoint. Subsequent
  owner-approved controls use the existing Job endpoints; they do not assign
  arbitrary states by column name. An eligible operator may edit the Job detail,
  pause, resume, retry, or cancel; the UI follows CORE rather than moving cards
  optimistically.
- Brand access is applied before the projection, totals and heartbeat joins.
  A worker assignment requires a fresh BUSY heartbeat matching the actual Job
  and a current non-completed task ID. Conflicting claims for the same task
  are omitted. Only the first six verified assignments are displayed.
- Stage, recorded running attempt and ready scene counts use the same Job
  data as the detailed view, not a percent. A failure summary is bounded and
  uses only the latest matching structured status event, not arbitrary Job
  message text. Detail links remain the source for full history and results.
- Navigation uses the existing Vertep web sidebar and theme. The approved
  Virtual Studio scope (#614) calls for this same brand-scoped CORE projection
  once Studio is implemented; Studio does not acquire board actions. Do not
  add a second lifecycle or task source.

## Validation and remaining acceptance

Local fixtures: enum coverage, per-brand filtering, heartbeat joins, scene and
attempt evidence, stale and conflicting heartbeats, and bounded failure
summaries. Browser fixtures cover mobile/desktop board, details, authorized
controls, read-only policy and confirmation, translation and evidence.

These fixtures do not establish deployment acceptance. On a separately
approved, isolated Production-like stand, confirm fresh registered Worker
heartbeat and actual task assignment, legitimate dead-letter/retry, maintenance
waiting, access scopes, and evidence on the tested image set. LAB/Research
would require separate adapters and approval. Do not mix those contexts into
the Production board.
