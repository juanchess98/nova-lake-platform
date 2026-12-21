# Module 12 - Reliable Operations

Status: built (2026-12-21) in two deliveries. Definition of Done: items 1 to 6 are done; item 7 waits for seven days (see its status below). Planned 2026-12-14, revised on 2026-12-18 with the measurements of the spike (phase 12.0) and two features: incidents that explain themselves, and data comparison. The spike is done and ADR-025 is accepted.

Modules 1 to 11 made each pipeline run trustworthy: the contract, blocking checks, write-audit-publish, environments. Nothing yet makes the platform trustworthy **between** runs. A review on 2026-12-14 found it stopped, and after starting it:

| Found | Evidence | Consequence |
| --- | --- | --- |
| The home page calls old data current | "main is up to date, published 4 days ago", while the contract fails freshness after 50 hours (`platform_console/home.py` looks only at whether the last run published) | People trust stale numbers |
| Production never refreshes on its own | The schedule `novalake_daily_refresh` exists and is stopped | Data is as old as the last manual run |
| Nobody is told | No sensor, webhook, or notification in the repository | A failure waits until someone looks |
| Services do not come back | No service has a restart policy; `novalake_ops` is a process started by hand | After a restart of Docker, everything is down |
| Postgres keeps WAL without limit | Slot `novalake_cdc`: 375 MB retained with 0 events waiting; its confirmed position did not move while the server's did; `max_slot_wal_keep_size` is -1 | The disk can fill, which stops Postgres and with it Nessie, Dagster, and the source |
| No copy of the catalog | No backup command or procedure | Losing the Postgres volume leaves the files in MinIO without a catalog |

On 2026-12-18 nothing had changed by itself, as expected: `main` was 8 days old, the schedule was still stopped, and 10,870 change events were waiting for a run.

Module 12 fixes these six, and adds two features that build on what exists:

- **Incidents that explain themselves.** When a run fails, the platform says what failed, why, and what to do, without a person reading logs.
- **Data comparison.** Before promoting a change, or after a surprising number, a person sees which rows and totals differ between two branches or two moments.

It adds no service.

## Goals

- **The platform says the truth about its data.** Every place that says "up to date" compares the last publish with the contract's freshness.
- **It runs without a person.** It starts with Docker, refreshes production daily, and catches up after the machine was off.
- **It asks for help.** A failure, stale data, or a stopped feed reaches a person once, with a link to the cause.
- **It shows what a change does to the data**, not only to the code.
- **It can be recovered.** A backup exists, its age is visible, and restoring it has been tested.

Not goals:

- monitoring tools (Prometheus, Grafana): more services to run on one machine. The read tools, Dagster, and the console already hold the facts.
- high availability, or remote access. The platform stays local and single-user (ADR-023).
- Iceberg snapshot expiry, faster Spark steps, and anomaly checks; customer history (SCD2) and personal data. Each is a later piece of work.
- new console pages. Only what the home page says changes here.

## Spike Results

Measured on 2026-12-15 on the running stack, and in an isolated copy restored from a backup. Feature tests on 2026-12-18.

| Question | Result | What it changes in this plan |
| --- | --- | --- |
| Does `lsn.flush.mode` stop the WAL from growing? | No. The slot stays one transaction behind, so nothing is released while `ops` is quiet. A heartbeat interval alone releases the backlog once, then stalls. An interval with a logical message releases it and keeps moving: 375 MB went under 1 MB | The heartbeat with a message replaces the flush mode |
| Are changes lost? | No. `ops` and Kafka held identical rows after changes made with Kafka stopped, and after Kafka Connect was killed three times during writes | The change is safe to make |
| Does a missed refresh run once? | Yes, with Dagster's default settings: a schedule without a partition set launches only the latest missed time | No catch-up setting is needed |
| Can a backup be restored? | Yes. The backup took 12 seconds with the stack running, the restore 31. All 31 tables had the same row counts, and revenue the same total | The design stands |
| Does Bronze survive new topics after a restore? | **No, and silently.** The orders job resumed at its stored offset, 15,164, in a new topic of 15,895 events. 64 orders were missing and every check passed | Bronze must recognize a new topic (phase 12.3), before backups exist |
| Does the connector recover when Kafka returns? | Not always. After one outage its task stayed `UNASSIGNED` for more than 2 minutes; after another, of 90 seconds, it recovered. Restarting Kafka Connect fixed it without loss | The feed alert looks at the task, not only at the connector |
| Can DuckDB compare two branches? | Yes. Three tables in 0.2 seconds. Against `run-9aa246f7` it found 43 changed days in `gold.daily_revenue`, and against `main` as of 2026-12-03 it found 30 | Comparison needs no new engine |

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
- The machine is often off at 06:00 UTC. Dagster evaluates a missed time when its daemon starts; a week off launches one run, not seven.
- Every long-running service gets `restart: unless-stopped`. `run_job down` still stops them all.
- `run_job up` starts the `novalake_ops` server on the host when it is not running, and `run_job down` stops the one it started.

### WAL of the change feed

The slot advances only when Debezium confirms a position, and Debezium confirms one only when an `ops` table changes. Dagster, Superset, Marquez, and Nessie write to the same Postgres server all the time, so WAL accumulates while `ops` is quiet.

- **Cause:** every minute (the spike tested every 10 seconds) the connector runs `SELECT pg_logical_emit_message(true, 'novalake-heartbeat', '')` in `novalake_ops` (`heartbeat.interval.ms`, `heartbeat.action.query`), so the slot always has a newer transaction to confirm. It writes no table, so `ops` and the contract do not change, and `message.prefix.exclude.list` keeps the messages out of Kafka.
- **New topics:** Bronze stores the Kafka topic id next to its offsets and rebuilds when it differs. An offset alone cannot tell a new topic from the old one.
- **Limit:** `max_slot_wal_keep_size` at 2 GB protects the disk. Past it Postgres drops the slot, and the connector needs a new snapshot: a feed to rebuild instead of a server that stops.
- **Warning:** a `WARN` check, `replication_slot_wal_in_range`, at half the limit. It is a new failure type, so it gets an evaluation scenario in `evals/scenarios.yaml`.

### Alerts

Dagster sensors read the health of `main` and report four events: a pipeline run failed, data went stale, the feed stopped (the connector or its task), and the backup is too old.

- **Once per incident:** the sensor's cursor keeps what is open. It sends one message when a problem starts and one when it ends.
- **Where:** the home page always. Outside the platform only when `NOVALAKE_ALERT_WEBHOOK_URL` is set in `.env` (a Slack, Teams, Discord, or ntfy address). It is empty by default: nothing leaves the machine unless a person decides it.
- **What:** the environment, the problem, its cause, and a link to the incident in the console. Never rows or business numbers.
- **Limit:** when Docker is off, nothing can alert. The first health evaluation after a start reports what went stale meanwhile.

### Feature 1: incidents that explain themselves

Today a failed run says which check failed. Finding out why means opening Dagster, the quarantine, the source file, and the lineage. The rules that do this already exist: the baseline agent of the evaluations (`evals/agents.py`) diagnoses every fault of `evals/scenarios.yaml` without a model, so without cost.

- **A read tool, `diagnose_run(run_id)`,** returns the cause, the dataset where it started, the evidence, the tables downstream, and the recommended action. The rules move from the evaluations into the platform, and the baseline agent calls them, so there is one copy, evaluated by the scenarios.
- **An incident is derived, not stored:** it opens with the first failed run of an environment and closes with its next publish. Repeated failures with the same cause are one incident.
- **A console page, `/incidents`:** the open ones first, then the history with how long each lasted. An incident shows its cause in one sentence, the evidence, what it blocks, and links to the code (`locate_source`) and the tool's guide.
- **When the rules do not know,** the page says so and shows the evidence. It never guesses a cause.
- **Agents must not read the answer.** The evaluations measure whether an agent can diagnose, so their harness hides `diagnose_run` from the agent being measured.

A button that asks an agent for a fix is a new console action (L4) and uses the owner's Claude plan. It is left for later.

### Feature 2: data comparison

A pull request shows how the code changed. Nothing shows what it does to the data, although each environment and feature already has its own data on a Nessie branch.

- **A read tool, `compare_data(table, base, other)`.** Each side is an environment, a branch, or a past publish of `main`. It returns the columns added and removed, the rows added, removed, and changed (matched by the contract's key), the totals of numeric columns on both sides, and a sample of changed rows with old and new values. Technical columns (names starting with `_`) are left out.
- **A console page, `/compare`:** a summary of every Gold and model table first (same or different), then one table in detail. It opens from a feature's page ("What changes in the data") and from a table's history ("Compare with the previous publish").
- **New code or new data?** Two branches can differ only because one loaded more events. The comparison reads how far each side processed the change feed, and says when they differ, before any number.
- **Before a promotion,** the confirmation page shows the summary. It informs, and does not block: a change may be the purpose.

### Backup and restore

`run_job backup` writes one dated folder: a dump of every Postgres database, a copy of the MinIO bucket, and a manifest with the Nessie hashes, sizes, and checksums.

- **Order:** Postgres first, then the files. Iceberg files never change after they are written, and nothing deletes them today, so every file the dumped catalog points to is in the later copy. The module that adds file cleanup must keep this true.
- **No run in progress:** the command refuses while a pipeline run is active, and says which.
- **Kafka is not copied.** Its topics are rebuilt from `ops` by a new snapshot. A restored Bronze holds offsets of the old topics, and `rebuild_reason` in `ingestion/cdc/bronze.py` notices a recreated topic only while the stored offset is past its end: the spike lost 64 orders this way. The topic id of phase 12.3 is therefore needed before a restore can be trusted.
- **Daily:** a job in the host's code location, after the production refresh, keeping the last seven.
- **Verified:** `run_job verify-backup` restores into temporary Postgres, MinIO, and Nessie containers, and compares the row count of every Gold table with the manifest. It never touches the platform's volumes.
- **Restore** replaces the platform's volumes. It asks for confirmation, like `run_job reset`.

The folder is `NOVALAKE_BACKUP_DIR`, outside the repository: the dumps hold customer emails and service accounts. The project lives inside OneDrive, so a folder beside it would upload every backup to the cloud. The default is `novalake-backups` in the user's home folder.

## Phases

Two deliveries, each with its own pull request, so the fixes do not wait for the features. Each phase is a commit.

### Delivery 1: the platform runs on its own

**Phase 12.0 - Spike and ADR-025.** Done: the tests (see Spike Results) and ADR-025.

**Phase 12.1 - Health and an honest home page.** Done (2026-12-21). `get_environment_health`, its registration in the MCP server and the console's `ReadTier`, and the headlines above. Tests: each state, the exact limits, a failed run over a fresh and over a stale publish, an environment without a schedule, and a service that does not answer.

**Phase 12.2 - Refresh and start on their own.** Done (2026-12-21). The schedule's start is `schedule_starts` in `governance/environments.yaml`; `python -m platform_ops.server start|stop|status` holds the logic both scripts call. A host process cannot restart with Docker: after a restart of the machine, `run_job up` (or `start`) brings the actions server back. The schedule, restart policies, and the `novalake_ops` server in `run_job up` and `down` (PowerShell and Bash). Tests: the schedule's default state follows `governance/environments.yaml`, and every long-running service in `infra/docker-compose.yml` has a restart policy.

**Phase 12.3 - Change feed.** Done (2026-12-21). The evaluation scenario is `cdc_wal_retained`; the retained WAL is now measured from the slot's restart position, which is what Postgres keeps on disk. The scenario can pass only once the change is in `main`: its run tag becomes an environment variable in `orchestration/assets.py`, which Dagster loads from `main`'s worktree (ADR-024). Before the merge, its run (1c46f274) evaluated the check with the default threshold and passed it. After the merge and `sync main`, `run_evals -Agent baseline -Scenarios cdc_wal_retained` must pass. The heartbeat, the WAL limit and its check, the topic id in Bronze, and the Ingestion page's wording (it says retained WAL is for events not yet captured, which is wrong when the source is quiet). Tests: a new topic longer than the stored offset rebuilds Bronze. Tables without a stored id take the current one without rebuilding. The new check gets an evaluation scenario, which the baseline agent must pass.

### Delivery 2: the platform explains itself

**Phase 12.4 - Incidents and alerts (feature 1).** Done (2026-12-21). On `main` the history has one incident, a publish that failed on a Nessie merge (HTTP 404): the rules call it unknown and show the error, where the baseline's old rule read "not found" as a missing source file. The backup alert arrives with phase 12.6. `diagnose_run`, the incidents page, the sensors, and the optional webhook. Tests: every scenario of `evals/scenarios.yaml` gets its expected cause from the tool; an unknown failure is reported as unknown; repeated failures are one incident; one message per incident and one on recovery; a webhook that fails does not fail the sensor; the harness hides the tool.

**Phase 12.5 - Data comparison (feature 2).** Done (2026-12-21). Every Gold and model table between `main` and `dev` compares in 1.1 seconds; against `run-9aa246f7` the page shows the 43 changed days of the spike, and both sides consumed the same events, so the difference is code. A past publish is `<branch>~<n>`, read from Nessie's history. `compare_data`, the page, and its entry points on features, tables, and promotions. Tests: added, removed, and changed rows; a changed column; equal tables; a table missing on one side; sides that processed different events.

**Phase 12.6 - Backup and restore.** Done (2026-12-21). A backup takes 9 seconds (248 MB) and its verification 26: 13 tables restored with the manifest's row counts. The daily job ran once from Dagster, and `get_environment_health` reads its age. The backup is a job of the host's location because the containers cannot see the backup folder. A restore was tested with fakes only: it replaces the platform's volumes, so a live test waits for the owner's go-ahead. The commands, the daily job, retention, verification, and the backup's age in `get_environment_health`. Tests: the manifest, retention that never deletes the last verified backup, the refusal during a run, and a damaged backup that fails verification.

**Phase 12.7 - Framework and documentation.** Done (2026-12-21). The framework needed no new item or change type: the new files match existing patterns (`tests/test_governance.py`). The Module 12 diagram adds no node: D2 0.10.1 cannot expand Module 1's diagram with one more, so alerts, backups, and the new tools are labels of existing components. The guides of Dagster, PostgreSQL, Kafka and Debezium, MinIO, MCP, evaluations, and the console; `CLAUDE.md`; the framework's item types; `docs/evolution.md`; the roadmap and the README; the diagrams. Then the Definition of Done.

## Framework

| Change | Type in `governance/framework.yaml` | Level |
| --- | --- | --- |
| `get_environment_health`, `diagnose_run`, `compare_data` | `new_read_tool` | L2 |
| `/incidents` and `/compare` | `new_console_page` | L2 |
| `replication_slot_wal_in_range` | `new_table_check` and `new_evaluation_scenario` | L2 |
| Production schedule on by default | `environment_change` | L4, in ADR-025 |
| Restart policies, WAL limit, backups | item `platform_technology` | L4, in ADR-025 |

No contract, schema, or measure changes.

## Decisions for the Owner

| Decision | Recommendation | Alternative |
| --- | --- | --- |
| Pull requests | Two, one per delivery | One at the end, as in Module 11 phase 7 |
| Order of the features | Incidents first: they share the work of the alerts | Comparison first, if reviewing changes matters more to you |
| Number of this module | Module 12, and streaming becomes Module 13: near-real-time data needs a platform that runs on its own | Keep streaming as 12 and call this 11.5 |
| Where alerts go | The home page now, the webhook when you choose a channel | Only the home page |
| Where backups go | The home folder, not synchronized | A OneDrive folder, which adds a copy off the machine and uploads customer emails |
| WAL limit | 2 GB | Larger, if the platform is often stopped for long while `ops` changes |

## Definition of Done

1. Restart Docker. Every service comes back without a command, and the missed refresh runs once. `run_job up` brings back the actions server, a host process.
2. Stop the schedule and let the data pass a limit (a short one, on a test contract). The home page, the read tool, and the alert say the same.
3. Break a check in a feature and run it: its incident names the cause and the recommended action, and nobody is alerted, since only production alerts. Pause the connector: one alert. Resume it: one recovery.
4. Change a Gold builder in a feature: the comparison shows exactly the affected rows and totals, and the promotion page shows the summary.
5. Leave `ops` quiet for an hour with the other services running. Retained WAL stays under 50 MB. Then run `simulate`: every change is captured.
6. Back up, verify, and read `gold.daily_revenue` from the temporary containers with the same rows as `main`.
7. Seven days of scheduled refreshes with no manual run, or the reason for each gap in the alerts.

## Risks

- **The heartbeat stops with the connector.** WAL then accumulates again. Mitigation: the feed alert and the limit.
- **A wrong diagnosis is worse than none.** Mitigation: the scenarios test every rule, the evidence is always shown, and an unknown cause is called unknown.
- **A comparison read as the effect of the code when it is new data.** Mitigation: the page says first when the two sides processed different events.
- **The WAL limit drops the slot after a long stop.** Mitigation: the check warns at half, and the guide documents the new snapshot. Bronze merges by key, so loading again does not duplicate rows.
- **More memory from the start of Docker.** The running stack used about 3.6 GB of the 15.4 GB available when idle. `run_job down` remains the way to free it.
- **Alerts that people ignore.** Mitigation: only production, only four events, once per incident.
- **A backup that cannot be restored.** Mitigation: verification is part of the module, and an unverified backup is reported as such.

### Status of the Definition of Done (2026-12-21, after the merge of delivery 2)

| Item | Status |
| --- | --- |
| 1. Docker restart | Done (2026-12-21, after the merge of PR 55). Docker Desktop restarted in about 30 seconds and 16 of the 17 running services came back without a command; the health script, the connector, both Dagster code locations, the six daemons, and the alert sensor answered, and `main` stayed trusted. The `novalake_ops` server, a host process, kept running. The JupyterLab container did not come back: it was created before this module added restart policies, and `run_job up` does not recreate the `lab` profile; recreated once, it has the policy. No refresh fell inside the outage, so the missed refresh rests on the spike's measurement |
| 2. One answer on stale data | Done, on the real case. `main` was 275 hours old (limit 50): the home page, `get_environment_health`, and the sensor's first tick all said `stale`. After a refresh the health is trusted with no problems |
| 3. Incidents and alerts | Done. A feature whose Gold builder dropped `pending_count` got an incident: `missing_columns` on `payment_success_rate`, from `matches_contract_schema`, with its action, and no alert. The run that published closed it. Pausing the connector sent one alert (`feed_stopped`; `stale` was not repeated) and resuming it one recovery. Found: the first run of that feature, created from `dev`, failed in `bronze_customers`, see below |
| 4. Comparison | Done. With `attempted_amount` counting paid payments only, `compare_data` between `main` and the feature found 1 of 13 tables different: 2,722 of 4,858 rows, only `attempted_amount`, total -9,057,647.73. A DuckDB query on `main`'s Silver predicted all three numbers. The promotion page showed its summary against `dev` |
| 5. WAL while `ops` is quiet | Done. 56 kB retained after more than an hour. `simulate` made 164 changes, and all 164 events reached the topics: orders 41, payments 42 (a delete is two events), shipments 25, order items 53, customers 3 |
| 6. Backup and verification | Done. 9 s backup (248 MB), 26 s verification, 13 tables with the manifest's row counts. The daily job ran once from Dagster |
| 7. Seven days unattended | Started on 2026-12-21: the schedule runs every day at 06:00 UTC |

Found while checking item 3: Dagster loads its definitions from `main`'s worktree and runs each environment's code. `dev` and `uat` were 18 and 17 commits behind `main`, so their code did not report the new `replication_slot_wal_in_range` check, and Dagster stopped `bronze_customers` ("did not yield … expected outputs"). The same holds for any feature created from `dev`. The diagnosis said `unknown`, which was right, with the error as its evidence. Environment branches must keep up with `main` when platform code merges into `main` directly. After the merge of PR 54, `dev` and `uat` were fast-forwarded to `main` with the owner's approval.
