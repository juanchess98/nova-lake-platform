# MinIO

## What it is in NovaLake

MinIO is the S3-compatible object storage of the lakehouse: the table files (data and Iceberg metadata) live in the bucket `novalake-lakehouse` under the `warehouse` prefix. Spark writes them, DuckDB and Cube read them, and Nessie points at them. Since Module 2 ([ADR-007](../decisions.md#adr-007-move-iceberg-warehouse-storage-to-s3-compatible-object-storage)).

## How to reach it

- Console: http://storage.novalake.localhost (or http://localhost:9001). Sign in with `NOVALAKE_S3_ACCESS_KEY` and `NOVALAKE_S3_SECRET_KEY` from `.env`.
- S3 API: http://localhost:9000.
- From the console: each data asset page links to its folder in MinIO.

## Common tasks

- Back up the bucket with the catalog: `run_job backup` copies the volume after dumping Postgres, so every file the catalog points to is in the copy ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- Look at a table's files: open its asset page in the console and follow the MinIO link.
- Check the bucket exists after a first start: `minio-init` creates it; the console's home page shows MinIO's health.

## Good practices

- Keep backups outside the project: `NOVALAKE_BACKUP_DIR` defaults to `~/novalake-backups`, because the project folder is synchronized and the backups hold customer emails ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- Never write or delete table files by hand: Iceberg tracks every file, and Spark jobs are the only writers ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- Keep credentials in `.env`, never in code or commits; the defaults of `.env.example` are local-only ([`CLAUDE.md`](../../CLAUDE.md), boundaries).
- Ask before `run_job reset`: it deletes the MinIO volume with every table ([`CLAUDE.md`](../../CLAUDE.md), boundaries).

## Known problems

- **The MinIO console asks for a login again.** It keeps its own session behind the gateway; sign in with the `.env` keys.
- **Storage grows with environments.** Each environment rebuilds its own tables, and run branches keep files until they are deleted. Delete diagnosed `run-*` branches and unused features.

## References

- [Module 2 - Storage Evolution](../architecture/module_02_storage_evolution.md).
- [ADR-007](../decisions.md#adr-007-move-iceberg-warehouse-storage-to-s3-compatible-object-storage); the roadmap's open decision on the MinIO distribution: [roadmap](../roadmap.md#open-decisions).
- MinIO documentation: https://min.io/docs/minio/container/index.html
