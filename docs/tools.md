# Tools

One guide per tool of the platform: what it is here, how to reach it, the tasks people do with it, the good practices, the problems seen on this platform, and where to read more. Each good practice links to the rule it summarizes (a convention of `CLAUDE.md`, an ADR, or a change type of `governance/framework.yaml`); the rule stays where it is enforced.

Every web interface has a name under `novalake.localhost` through the [gateway](tools/gateway.md). The [console](tools/console.md) shows each tool's health on its home page, and on the tool's guide.

| Tool | Role | Guide |
| --- | --- | --- |
| Dagster | Orchestration: assets, checks, runs, schedules, and the console's actions | [Dagster](tools/dagster.md) |
| Spark | Compute: the jobs, the only writer of tables | [Spark](tools/spark.md) |
| Apache Iceberg | Table format: snapshots, schema evolution, table properties | [Iceberg](tools/iceberg.md) |
| Project Nessie | Catalog with branches: environments, runs, write-audit-publish | [Nessie](tools/nessie.md) |
| MinIO | Object storage for table files | [MinIO](tools/minio.md) |
| PostgreSQL | The operational source (`ops`) and the services' state | [PostgreSQL](tools/postgres.md) |
| Debezium and Kafka | Change data capture from `ops` into Bronze | [Kafka and Debezium](tools/kafka-debezium.md) |
| DuckDB | Read-only queries on any branch | [DuckDB](tools/duckdb.md) |
| Marquez | Lineage per environment | [Marquez](tools/marquez.md) |
| Cube | The governed measures | [Cube](tools/cube.md) |
| Apache Superset | The reference dashboards | [Superset](tools/superset.md) |
| Caddy | The gateway: one name per web interface | [Gateway](tools/gateway.md) |
| NovaLake console | Pages over the read tier, environments, actions, and this wiki | [Console](tools/console.md) |
| MCP servers | The read tier and the branch-write tier for agents | [MCP servers](tools/mcp.md) |
| JupyterLab | Notebooks for exploration (`lab` profile) | [JupyterLab](tools/jupyterlab.md) |
| Agent evaluations | Scored runs of agents on injected faults, fixes, builds, and questions | [Evaluations](tools/evaluations.md) |

The data contract, the pipeline registry, and the operating framework are not tools: [the framework](framework.md) explains them, and [the evolution](evolution.md) shows how every component fits.
