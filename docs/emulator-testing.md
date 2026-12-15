# Emulator testing

Optional integration tests against local platform emulators. These are
**not** part of `scripts/verify.sh` (no network, no extra installs in the
default gate). They validate command/output shapes and state transitions
that fakes cannot prove, without a cloud account.

## MiniLake (Databricks) — validated 2026-12-15

[MiniLake](https://dmux.github.io/minilake/) is a local Databricks API
emulator. Run used for validation:

- MiniLake **1.9.3** (`pip install minilake`), `MINILAKE_JOB_EXECUTOR=subprocess`
  (no Docker in the test VM), port 18000, any token accepted.
- Databricks CLI **v1.31.0** (official binary), `DATABRICKS_HOST=http://localhost:18000`.
- `databricks-sdk` **0.176.0** for SDK-shape checks.

What ran green (`bash scripts/minilake-e2e.sh --require`):

1. Workspace import of ok/fail/sleep scripts via real CLI (`--format AUTO`;
   MiniLake does not implement `RAW` import).
2. `databricks jobs submit --no-wait -o json` through the ledger PATH shim
   returned `{"run_id": N}`; ledger recorded `submitted`, never completed.
3. Poller (writer-routed) transitioned success → `completed`, failure →
   `remote_state=failed`, long-running stayed `submitted`/`running`,
   `cancel-run` → `remote_state=cancelled` (`CANCELED` spelling mapped).
4. Claim linked with `supports_if_passes` became `supported` with
   `evidence_identity_json`; editing the declared evidence file made it
   `stale` on read. Exact resubmit command was guard-`block`ed.
5. Kill switch ON: shim passed through and recorded no new experiment.
6. Resume/search/metrics/status JSON surfaces; poller recorded **zero**
   self-experiments for its own `get-run` calls (bug found by harness
   design: poller now sets `LEDGER_SHIM_ACTIVE=1` for status subprocesses).
7. SDK checks: `jobs.list/get_run`, warehouse create (RUNNING), SQL
   statement execution `SELECT 1,2` → SUCCEEDED `[[1,2]]`, saved job
   create + `run_now` → TERMINATED/SUCCESS. CLI `jobs run-now --no-wait`
   returns `{"number_in_job": N, "run_id": N}`; extractor handles it.

Sanitized captured shapes: `tests/fixtures/minilake-databricks-shapes.json`,
asserted by `tests/test_emulator_fixtures.py` in the default suite.

Run it yourself:

```bash
pip install minilake
# install Databricks CLI from https://docs.databricks.com/dev-tools/cli/install.html
MINILAKE_JOB_EXECUTOR=subprocess minilake --port 18000 &
bash scripts/minilake-e2e.sh --require
```

Without `--require`, missing MiniLake/CLI prints `SKIP` and exits 0.
Windows: `powershell -ExecutionPolicy Bypass -File scripts\minilake-e2e.ps1`
(not yet run on a real Windows machine).

### What this does not prove

MiniLake emulates the Databricks REST/CLI surface; it is not Databricks
cloud. Still unvalidated: real workspace auth/OAuth, Unity Catalog
governance, serverless/cluster startup behavior, permissions, quotas,
rate limits, and any output-shape drift in the real service. Treat the
Databricks profile as **emulator-validated, cloud-unvalidated**.

## cloudemu ADF + BigQuery — checked 2026-12-15

[cloudemu](https://github.com/stackshy/cloudemu) **v2.15.1** release
binary (SHA-256 verified), Azure HTTPS endpoint + GCP endpoint.
It claims `azure/datafactory` (api-version 2018-06-01). Reality:

- Resource group create: 201. Factory create/get: 201/200,
  `provisioningState=Succeeded`, system-assigned identity present.
- Pipeline PUT, `createRun`, pipeline-run GET, `queryPipelineRuns`,
  cancel: **404 `data factory sub-resource is not supported`** for all.
- cloudemu BigQuery is metadata-only: dataset/table create 200,
  `POST /queries` and `POST /jobs` **405 method not allowed**.

Verdict: cloudemu validates factory CRUD shapes only. ADF
pipeline-run shapes remain **not validated**. Harness:
`bash scripts/cloudemu-adf-e2e.sh --require` with
`CLOUDEMU_AZURE_ENDPOINT=https://127.0.0.1:4568` (skip-clean without).

## BigQuery — goccy emulator validated 2026-12-15

goccy/bigquery-emulator **v0.6.1** linux-amd64 binary, REST port
19050, project `test`. Green twice via
`bash scripts/bigquery-emulator-e2e.sh --require`:

- Dataset/table create, insertAll, sync query `SELECT n` → row `7`,
  `jobComplete=true`; bad table → HTTP 400 `Table not found`.
- `jobs` insert with `jobReference` → `status.state=DONE`; failed job
  carries `errorResult` in insert response. Note emulator quirk:
  `jobs.get` for the failed job drops `errorResult` (real BigQuery
  retains it); `getQueryResults` returns 400. Poller therefore maps
  DONE+errorResult→failed, DONE alone→succeeded, and a failed job
  polled only via `jobs.get` on this emulator could read succeeded.
- Cancel of a DONE job returns 200 with the job, state stays DONE.
- Ledger integration: new `bigquery` profile detects
  `bq query|load|extract|cp --nosync`, extracts `jobReference.jobId`,
  persists project/location, poller runs
  `bq show --format=json --job=true --project_id=.. --location=.. JOB`
  and maps PENDING/RUNNING/DONE(+errorResult). Record+poller against
  emulator job: submitted → completed.

Sanitized shapes: `tests/fixtures/cloudemu-bigquery-shapes.json`.
BigQuery profile is **emulator-validated, real-GCP-unvalidated**
(auth, IAM, quotas, bq CLI exact output, load/extract jobs untested).

## Azure / ADF — other emulators

- LocalStack for Azure (public preview) emulates 40+ Azure services via
  Azure CLI/Bicep/Terraform, but its published service list does **not**
  include Azure Data Factory. Checked 2026-12-15; not installed because
  it cannot exercise `az datafactory pipeline create-run` /
  `pipeline-run show`.
- Azurite (official Azure Storage emulator) smoke-tested 2026-12-15:
  Blob/Queue/Table listeners up; container create + blob upload/download
  round-trip via `azure-storage-blob` succeeded. Storage only; irrelevant
  to ADF pipeline-run shapes except as proof the emulator route was tried.

ADF profile therefore remains **simulated only**. Closing it needs a real
low-cost Azure subscription: isolated resource group, empty Data Factory,
budget alert, least-privilege service principal, then success/failure/
cancel pipeline runs through shim + poller, and resource-group deletion.

## Validated vs simulated matrix

| Surface | Emulator-validated | Simulated (fakes/fixtures) | Real cloud |
|---|---|---|---|
| Databricks submit/run-now/get-run/cancel shapes | MiniLake + CLI v1.31.0 | yes | no |
| Databricks SDK jobs/SQL/warehouse | MiniLake + SDK 0.176.0 | yes | no |
| ADF create-run/pipeline-run show | cloudemu factory CRUD only; sub-resources 404 | yes | no |
| BigQuery query/jobs insert/get/cancel | goccy v0.6.1 REST | yes | no |
| Azure Storage blob | Azurite | n/a | no |
| Claude Code hooks | no | yes | no |
| Windows writer/shims/scripts | simulated branches; Wine crashed in VM (see docs/windows-testing.md) | yes | no real Windows run |
