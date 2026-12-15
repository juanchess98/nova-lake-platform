# Module 12 - Reliable Operations (Plan)

Status: planned (2026-12-14). It needs ADR-025, written as proposed and accepted with the results of the spike (phase 12.0).

Modules 1 to 11 made each pipeline run trustworthy: the contract, blocking checks, write-audit-publish, environments. Nothing yet makes the platform trustworthy **between** runs. A review on 2026-12-14 found it stopped, and after starting it:

| Found | Evidence | Consequence |
| --- | --- | --- |
| The home page calls old data current | "main is up to date, published 4 days ago", while the contract fails freshness after 50 hours (`platform_console/home.py` looks only at whether the last run published) | People trust stale numbers |
| Production never refreshes on its own | The schedule `novalake_daily_refresh` exists and is stopped | Data is as old as the last manual run |
| Nobody is told | No sensor, webhook, or notification in the repository | A failure waits until someone looks |
| Services do not come back | No service has a restart policy; `novalake_ops` is a process started by hand | After a restart of Docker, everything is down |
| Postgres keeps WAL without limit | Slot `novalake_cdc`: 375 MB retained with 0 events waiting; its confirmed position did not move while the server's did; `max_slot_wal_keep_size` is -1 | The disk can fill, which stops Postgres and with it Nessie, Dagster, and the source |
| No copy of the catalog | No backup command or procedure | Losing the Postgres volume leaves the files in MinIO without a catalog |

Module 12 fixes these six. It adds no service.

## Goals

- **The platform says the truth about its data.** Every place that says "up to date" compares the last publish with the contract's freshness.
- **It runs without a person.** It starts with Docker, refreshes production daily, and catches up after the machine was off.
- **It asks for help.** A failure, stale data, or a stopped feed reaches a person once, with a link to the cause.
- **It can be recovered.** A backup exists, its age is visible, and restoring it has been tested.

Not goals:

- monitoring tools (Prometheus, Grafana): more services to run on one machine. The read tools, Dagster, and the console already hold the facts.
- high availability, or remote access. The platform stays local and single-user (ADR-023).
- Iceberg snapshot expiry, faster Spark steps, and anomaly checks; customer history (SCD2) and personal data. Each is a later piece of work.
- new console pages. Only what the home page says changes here.

## Design

### One answer about health

A new read tool, `get_environment_health(env)`, answers "can I trust this environment now?" with data other tools already hold:

- **freshness:** hours since the last publish against the contract's limits: `fresh`, `warning` (26 hours), `stale` (50 hours), or `never published`;
- **last run:** its outcome, and whether it published;
- **schedule:** running or stopped, and the next refresh;
- **feed:** the connector's state, the events waiting, the WAL retained, and its limit;
- **backup:** the age of the last one, and whether it was verified.

The home page, the alerts, and agents all read this tool, so they cannot disagree. Freshness comes from the last *publish*, not the last run: a failed run leaves the age of the previous publish showing. Environments without a schedule (`uat`, `dev`, features) report their age and never count as stale.

| State | Home page headline |
| --- | --- |
| Published within limits | main is up to date, published 3 hours ago. |
| Over the warning limit | main is due for a refresh: published 30 hours ago. |
| Over the failure limit | main is out of date: published 4 days ago, the limit is 50 hours. |
| Last run failed, earlier publish within limits | The last run did not publish. main holds data from 20 hours ago. |

### Refresh and start

- The schedule of `main` starts as running, declared in `governance/environments.yaml` rather than clicked in Dagster.
- The machine is often off at 06:00 UTC. Dagster evaluates a missed time when its daemon starts; with `max_catchup_runs` set to 1, a week off launches one run, not seven.
- Every long-running service gets `restart: unless-stopped`. `run_job down` still stops them all.
- `run_job up` starts the `novalake_ops` server on the host when it is not running, and `run_job down` stops the one it started.

### WAL of the change feed

The slot advances only when Debezium confirms a position, and Debezium confirms one only when an `ops` table changes. Dagster, Superset, Marquez, and Nessie write to the same Postgres server all the time, so WAL accumulates while `ops` is quiet.

- **Cause:** set `lsn.flush.mode` to `connector_and_driver`. The installed connector (3.7.1) documents it as the mode that prevents WAL growth on low-activity databases, by confirming the server's keepalive position. It needs no heartbeat table, so `ops` and the contract do not change. If the spike shows it is not enough, the fallback is `heartbeat.interval.ms` with an action query.
- **Limit:** `max_slot_wal_keep_size` at 2 GB protects the disk. Past it Postgres drops the slot, and the connector needs a new snapshot: a feed to rebuild instead of a server that stops.
- **Warning:** a `WARN` check, `replication_slot_wal_in_range`, at half the limit. It is a new failure type, so it gets an evaluation scenario in `evals/scenarios.yaml`.

### Alerts

Dagster sensors read the health of `main` and report four events: a pipeline run failed, data went stale, the feed stopped, and the backup is too old.

- **Once per incident:** the sensor's cursor keeps what is open. It sends one message when a problem starts and one when it ends.
- **Where:** the home page always. Outside the platform only when `NOVALAKE_ALERT_WEBHOOK_URL` is set in `.env` (a Slack, Teams, Discord, or ntfy address). It is empty by default: nothing leaves the machine unless a person decides it.
- **What:** the environment, the problem, the failed check or step, and a link to the console. Never rows or business numbers.
- **Limit:** when Docker is off, nothing can alert. The first health evaluation after a start reports what went stale meanwhile.

### Backup and restore

`run_job backup` writes one dated folder: a dump of every Postgres database, a copy of the MinIO bucket, and a manifest with the Nessie hashes, sizes, and checksums.

- **Order:** Postgres first, then the files. Iceberg files never change after they are written, and nothing deletes them today, so every file the dumped catalog points to is in the later copy. The module that adds file cleanup must keep this true.
- **No run in progress:** the command refuses while a pipeline run is active, and says which.
- **Kafka is not copied.** Its topics are rebuilt from `ops` by a new snapshot. A restored Bronze holds offsets of the old topics, and `rebuild_reason` in `ingestion/cdc/bronze.py` notices a recreated topic only while the stored offset is past its end. The restore must therefore force the rebuild rather than rely on it.
- **Daily:** a job in the host's code location, after the production refresh, keeping the last seven.
- **Verified:** `run_job verify-backup` restores into temporary Postgres, MinIO, and Nessie containers, and compares the row count of every Gold table with the manifest. It never touches the platform's volumes.
- **Restore** replaces the platform's volumes. It asks for confirmation, like `run_job reset`.

The folder is `NOVALAKE_BACKUP_DIR`, outside the repository: the dumps hold customer emails and service accounts. The project lives inside OneDrive, so a folder beside it would upload every backup to the cloud. The default is `novalake-backups` in the user's home folder.

## Phases

### Phase 12.0 - Spike and ADR-025

Four questions, answered on the running stack:

1. Does `lsn.flush.mode` release the 375 MB while `ops` is quiet, and is a change made right after still captured?
2. Does a daemon that was off at the scheduled time launch exactly one run when it starts?
3. Can a backup be restored into temporary containers, and does every Gold table return its rows?
4. After a restore with new topics, does Bronze rebuild fully, even when the new topic has already grown past the stored offset?

Result: ADR-025 accepted, with the answers.

### Phase 12.1 - Health and an honest home page

`get_environment_health`, its registration in the MCP server and the console's `ReadTier`, and the headlines above. Tests: each state, the exact limits, a failed run over a fresh and over a stale publish, an environment without a schedule, and a service that does not answer.

### Phase 12.2 - Refresh and start on their own

The schedule, the catch-up limit, restart policies, and the `novalake_ops` server in `run_job up` and `down` (PowerShell and Bash). Tests: the schedule's default state follows `governance/environments.yaml`, and every long-running service in `infra/docker-compose.yml` has a restart policy.

### Phase 12.3 - Change feed

The flush mode, the WAL limit, the check, the Ingestion page's wording (it says retained WAL is for events not yet captured, which is wrong when the source is quiet), and the evaluation scenario, which the baseline agent must pass.

### Phase 12.4 - Alerts

The sensors, their messages, and the optional webhook. Tests: one message per incident and one on recovery, no repeat while it stays open, no message without an address, and a webhook that fails without failing the sensor.

### Phase 12.5 - Backup and restore

The commands, the daily job, retention, verification, and the backup's age in `get_environment_health`. Tests: the manifest, retention that never deletes the last verified backup, the refusal during a run, and a damaged backup that fails verification.

### Phase 12.6 - Framework and documentation

The guides of Dagster, PostgreSQL, Kafka and Debezium, MinIO, and the console; `CLAUDE.md`; the framework's item types; `docs/evolution.md`; the roadmap and the README; the diagrams. Then the Definition of Done.

As in Module 11 phase 7, each phase is a commit on one branch, with one pull request at the end. Phases 12.1 and 12.3 are useful alone and can be released first.

## Framework

| Change | Type in `governance/framework.yaml` | Level |
| --- | --- | --- |
| `get_environment_health` | `new_read_tool` | L2 |
| `replication_slot_wal_in_range` | `new_table_check` and `new_evaluation_scenario` | L2 |
| Production schedule on by default | `environment_change` | L4, in ADR-025 |
| Restart policies, WAL limit, backups | item `platform_technology` | L4, in ADR-025 |

No contract, schema, or measure changes.

## Decisions for the Owner

| Decision | Recommendation | Alternative |
| --- | --- | --- |
| Number of this module | Module 12, and streaming becomes Module 13: near-real-time data needs a platform that runs on its own | Keep streaming as 12 and call this 11.5 |
| Where alerts go | The home page now, the webhook when you choose a channel | Only the home page |
| Where backups go | The home folder, not synchronized | A OneDrive folder, which adds a copy off the machine and uploads customer emails |
| WAL limit | 2 GB | Larger, if the platform is often stopped for long while `ops` changes |

## Definition of Done

1. Restart Docker. Every service and the actions server come back without a command, and the missed refresh runs once.
2. Stop the schedule and let the data pass a limit (a short one, on a test contract). The home page, the read tool, and the alert say the same.
3. Break a check in a feature and run it: no alert, since only production alerts. Pause the connector: one alert. Resume it: one recovery.
4. Leave `ops` quiet for an hour with the other services running. Retained WAL stays under 50 MB. Then run `simulate`: every change is captured.
5. Back up, verify, and read `gold.daily_revenue` from the temporary containers with the same rows as `main`.
6. Seven days of scheduled refreshes with no manual run, or the reason for each gap in the alerts.

## Risks

- **The flush mode confirms a position before its change is safe in Kafka.** That would lose changes. Mitigation: spike question 1 makes changes during and right after quiet periods and compares `ops` with Bronze, and ADR-025 records the result.
- **The WAL limit drops the slot after a long stop.** Mitigation: the check warns at half, and the guide documents the new snapshot. Bronze merges by key, so loading again does not duplicate rows.
- **More memory from the start of Docker.** The running stack used about 3.6 GB of the 15.4 GB available when idle. `run_job down` remains the way to free it.
- **Alerts that people ignore.** Mitigation: only production, only four events, once per incident.
- **A backup that cannot be restored.** Mitigation: verification is part of the module, and an unverified backup is reported as such.
