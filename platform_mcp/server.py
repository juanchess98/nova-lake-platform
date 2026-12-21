"""NovaLake platform MCP server (Module 7, ADR-018).

Exposes the read-only tools in ``platform_mcp.tools`` over the Model Context Protocol. Every tool
is in the ``read`` permission tier: it carries ``readOnlyHint`` and cannot change tables, branches,
runs, or files. Write tiers (branch-scoped writes, Module 9) will be separate servers or tools,
never added to this one; publishing to ``main`` stays a human decision.

Run it (inside a NovaLake container, where the services resolve by name)::

    python -m platform_mcp.server                                  # stdio, for a local MCP client
    python -m platform_mcp.server --transport streamable-http      # http://0.0.0.0:8765/mcp

The ``mcp`` Compose service runs the HTTP transport on http://localhost:8765/mcp.
"""

import argparse
import functools
import logging
import os
import sys
from typing import Any, Callable, Dict, List, Optional

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from platform_mcp.clients import ServiceError
from platform_mcp.readonly_sql import QueryRefused
from platform_mcp.tools import PlatformTools

SERVER_NAME = "novalake"
PERMISSION_TIER = "read"
DEFAULT_PORT = 8765
LOGGER = logging.getLogger("novalake.mcp")

INSTRUCTIONS = """\
Read-only tools for operating the NovaLake lakehouse (Spark + Iceberg + Nessie, orchestrated by Dagster).

Pipeline: sources -> bronze (as loaded) -> silver (validated; rejected rows go to quarantine with
reasons) -> gold (data products). Scheduled runs load bronze from the operational Postgres through change
data capture (Debezium -> Kafka, merged incrementally); CSV runs and fault-injection evaluations load the
raw CSV files instead (the run's bronze metadata says "source": "cdc" or "csv").

Environments (list_environments): main is production; uat and dev, and features (feature/<name>), each pair
a git branch (code) with a Nessie branch (data) of the same name. A pipeline run refreshes one environment:
it writes to its own Nessie branch run-<first 8 chars of the run id>, forked from the environment's branch,
and is merged into that environment only when every blocking (ERROR) check passed. Evaluation runs (job
novalake_eval) never publish. Tools take env (or ref) to look at an environment; the default is main.
metadata/datasets.yaml is the data contract.

To diagnose a run: get_run_status first (step errors, failed and warning checks, row counts), then follow
the evidence with describe_dataset, inspect_source_file (CSV runs), get_ingestion_status (CDC runs),
get_rejections, run_quality_check, get_lineage, and query (DuckDB, one SELECT, on main or the run's branch).
get_table_history says when a table's row count changed and how long an environment went without a publish.
Whether an environment's data can be trusted now (its age against the contract, its schedule, the feed):
get_environment_health. Why a run failed, and the incidents of an environment: diagnose_run, list_incidents.

Business questions (revenue, orders, average order value, payment success, delivery rates): list_metrics,
then query_metric. They answer with the governed measures of the semantic layer (Cube), defined once,
reconciled with the Gold data products, and read from main. query_metric with env previews another
environment's numbers to check a change; never report them as the business's. Do not recompute a KPI with query: an
aggregate written by hand can count what the measure excludes (for example orders that are not completed).

How to use a tool of the platform, and its good practices: search_docs, then read_doc (the guides are under
docs/tools/); list_docs gives the whole documentation tree. The documentation is read from the environment's
tree, so a feature shows its own changes.

Before changing anything (a file, the contract, a check), ask get_change_policy who decides it and what must
change with it. A change above your level (a contract change, a new technology, a published schema) is
reported to a human, not made.
"""

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _safe(tool: Callable[..., Dict[str, Any]]) -> Callable[..., Dict[str, Any]]:
    """Return platform errors to the agent as data, so it can adjust instead of failing the call."""

    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        try:
            return tool(*args, **kwargs)
        except (ServiceError, QueryRefused, ValueError, KeyError) as error:
            return {"error": str(error).strip("'\"")}
        except Exception as error:  # noqa: BLE001 - e.g. a DuckDB catalog or binder error in a query
            LOGGER.exception("Tool %s failed", tool.__name__)
            return {"error": f"{type(error).__name__}: {str(error)[:500]}"}

    return wrapper


def build_server(tools: Optional[PlatformTools] = None) -> MCPServer:
    platform = tools or PlatformTools()
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)

    def list_datasets() -> Dict[str, Any]:
        """List every dataset in the data contract (6 entities, 6 Gold data products) with its tables,
        version, owner, and description."""
        return platform.list_datasets()

    def describe_dataset(name: str) -> Dict[str, Any]:
        """Describe one dataset (for example "orders" or "daily_revenue"): columns with types, nullability
        and constraints, the Silver rule names they generate, keys, foreign keys, freshness, the tables that
        hold it, each table's checks (ERROR blocks downstream, WARN does not), and the job that writes it."""
        return platform.describe_dataset(name)

    def list_environments() -> Dict[str, Any]:
        """The environments (main is production, uat, dev) and the features (feature/<name>) that exist: each
        one's git branch (code) and Nessie branch (data), where it is promoted from, its schedule, its lineage
        namespace, and its latest pipeline run. Pass an environment's name as env to the other tools."""
        return platform.list_environments()

    def list_runs(limit: int = 10, job: str = "", env: str = "") -> Dict[str, Any]:
        """List recent Dagster runs, newest first: run id, job (novalake_pipeline or novalake_eval), the
        environment it ran in, status, times, and tags. env (main, uat, dev, feature/<name>) keeps one
        environment's runs."""
        return platform.list_runs(limit, job, env)

    def get_run_status(run_id: str) -> Dict[str, Any]:
        """Status of one run (full id or the 8-character prefix): step results, step failures and the
        error each job logged (its exception), failed blocking checks, warning checks, row counts and rejection counts per table, the run's
        environment, its Nessie branch and whether it still exists."""
        return platform.get_run_status(run_id)

    def get_table_history(table: str, env: str = "main", limit: int = 30) -> Dict[str, Any]:
        """A table's history in one environment (main, uat, dev, feature/<name>), newest first: each pipeline
        run that wrote it, when (epoch seconds), its row count, and whether the run published into the
        environment. Also the contract's freshness in hours. Use it to see when row counts changed, or how long
        an environment went without a publish."""
        return platform.get_table_history(table, env, limit)

    def get_environment_health(env: str = "main") -> Dict[str, Any]:
        """Whether an environment (main, uat, dev, feature/<name>) can be trusted now: the age of its last
        publish against the contract's freshness (fresh, due, stale, never_published; unscheduled environments
        run on demand and are never stale), its last pipeline run and whether it published, its schedule, and
        the change feed (connector, retained WAL). problems lists what needs a person, each fail or warn. Ask it
        first when someone asks whether the data is current."""
        return platform.get_environment_health(env)

    def diagnose_run(run_id: str) -> Dict[str, Any]:
        """The cause of a pipeline run that failed or warned, from its evidence: one of the platform's known
        causes (missing or empty source, missing or unexpected columns, invalid values, broken references, change
        feed down, WAL retained) or unknown when the rules do not recognize it, the dataset where it started, the
        checks, the evidence, the tables downstream, and the recommended action."""
        return platform.diagnose_run(run_id)

    def compare_data(table: str = "", base: str = "main", other: str = "dev") -> Dict[str, Any]:
        """What changes in the data between two sides: environments (main, uat, dev, feature/<name>), branches,
        or a past commit (main@<hash>, or main~1 for main before its latest publish). Without table: every Gold
        data product and model table, same or different. With table (such as "gold.daily_revenue"): columns
        added or removed, rows added, removed, and changed by the contract's key, totals of numeric columns, and
        a sample of changed rows. feed says whether the sides loaded different change events (new data, not
        code). Use it to review what a feature or a promotion does to the data."""
        return platform.compare_data(table, base, other)

    def list_incidents(env: str = "main") -> Dict[str, Any]:
        """An environment's incidents: open ones, then closed ones with how long they lasted. An incident spans
        the pipeline runs that did not publish, from the first one to the next successful run; failures in a row
        with the same cause are one incident."""
        return platform.list_incidents(env)

    def get_asset_checks(table: str, run_id: str = "", env: str = "") -> Dict[str, Any]:
        """Check results for one table, such as "silver.orders" or "bronze.products", in a run
        (default: the latest run that checked it, in the environment env if given)."""
        return platform.get_asset_checks(table, run_id, env)

    def list_branches() -> Dict[str, Any]:
        """Nessie branches: main (published production data), each environment's and feature's branch (marked
        with its environment), and run-<id> branches kept by failed or unpublished runs, with the tables each
        run branch changed."""
        return platform.list_branches()

    def get_lineage(dataset: str, depth: int = 10, env: str = "main") -> Dict[str, Any]:
        """Upstream and downstream datasets and jobs of a table ("silver.orders") or raw file
        ("data/raw/orders.csv"), from OpenLineage events collected by Marquez, in one environment (each
        environment reports in its own namespace)."""
        return platform.get_lineage(dataset, depth, env)

    def query(sql: str, ref: str = "main", limit: int = 100) -> Dict[str, Any]:
        """Run one read-only SQL SELECT with DuckDB over the Iceberg tables at a Nessie ref ("main", an
        environment such as "dev", or a run branch such as "run-1a2b3c4d"). Tables are novalake.<layer>.<table>, for example
        novalake.silver.orders. DESCRIBE, SHOW, and SUMMARIZE work too. At most 500 rows."""
        return platform.query(sql, ref, limit)

    def run_quality_check(table: str, ref: str = "main") -> Dict[str, Any]:
        """Re-check a table on any ref against its contract, without Spark: row count, contract columns
        and types, key uniqueness, NULLs in required columns; for quarantine tables, rejections by reason."""
        return platform.run_quality_check(table, ref)

    def get_rejections(entity: str, ref: str = "main", samples: int = 5) -> Dict[str, Any]:
        """Rows Silver rejected for an entity (orders, customers, ...) on a ref: total, counts by rule name
        (such as unknown_customer or invalid_order_status), and samples with the original raw record."""
        return platform.get_rejections(entity, ref, samples)

    def inspect_source_file(entity: str, run_id: str = "") -> Dict[str, Any]:
        """The raw CSV file an entity is loaded from: whether it exists, header compared with the contract
        columns, row count, and sample rows. Pass the run id to inspect the files that run read."""
        return platform.inspect_source_file(entity, run_id)

    def get_ingestion_status(ref: str = "main") -> Dict[str, Any]:
        """Health of the CDC feed (Postgres -> Debezium -> Kafka -> Bronze) on a Nessie branch: the Debezium
        connector's state and error, the Postgres replication slot and the WAL it retains, and per table the
        Kafka end offset, the offset Bronze consumed, the lag between them, and Silver's watermark.
        Use it when Bronze looks stale, a cdc_connector_running check warns, or a CDC load failed."""
        return platform.get_ingestion_status(ref)

    def get_change_policy(target: str) -> Dict[str, Any]:
        """Who decides a change and what it needs, from the operating framework (ADR-021). target is a
        repository path (for example "transformations/silver_to_gold/daily_revenue.py"; new files are
        classified by pattern) or a change id (for example "add_entity_column", "tighten_constraint",
        "change_kpi_meaning"; an unknown target returns the list). Returns the item type, its decision level
        (L0 observe, L1 propose, L2 change, L3 contract: the data owner, L4 architecture: an ADR) and owner,
        what must change in the same pull request, the version bump, what enforces it, and the actions no
        level allows. Ask before acting; report a change above your level instead of making it."""
        return platform.get_change_policy(target)

    def locate_source(target: str, env: str = "main") -> Dict[str, Any]:
        """Where a detail is defined, to change it: the files and 1-based lines that own a table
        ("silver.orders"), one of its checks ("gold.daily_revenue#not_empty"), or a governed measure
        ("orders.revenue"): the job, the contract entry, the pinned definition, the registry, the cube. Also the
        change policy of the first file: its item type, level, and the change types with what changes together.
        env "feature/<name>" reads that feature's worktree; main, uat, and dev read the project checkout, because
        environment worktrees are never edited (changes reach them through a pull request)."""
        return platform.locate_source(target, env)

    def list_docs(env: str = "main") -> Dict[str, Any]:
        """The platform's documentation as a wiki, in one environment (main, uat, dev, feature/<name>): the page
        tree (README.md, then docs/ by folder), each page's path, title, and ## headings, and the tree and commit
        read. The tool guides (how to reach each tool, common tasks, good practices, known problems) are under
        docs/tools/."""
        return platform.list_docs(env)

    def read_doc(path: str, env: str = "main") -> Dict[str, Any]:
        """One documentation page as Markdown ("docs/evolution.md", "docs/tools/dagster.md", "README.md"), or one
        image under docs/ as base64, from the environment's tree. Only README.md and docs/ are served."""
        return platform.read_doc(path, env)

    def search_docs(query: str, env: str = "main", limit: int = 20) -> Dict[str, Any]:
        """Search the documentation of an environment: pages with every word of the query, best first, each with
        the matching section's heading and an excerpt. Then read_doc the page."""
        return platform.search_docs(query, env, limit)

    def list_metrics() -> Dict[str, Any]:
        """The governed business measures (for example orders.revenue, orders.avg_order_value,
        payments.payment_success_rate, shipments.delivery_rate) with description, owner, and version; the
        dimensions to group and filter them by, per cube; the joins between cubes; the flat views for BI tools
        (sales, product_sales, ...); and the time granularities and filter operators query_metric accepts."""
        return platform.list_metrics()

    def query_metric(
        measures: List[str],
        dimensions: Optional[List[str]] = None,
        filters: Optional[List[Dict[str, Any]]] = None,
        time_range: Optional[Dict[str, Any]] = None,
        order: Optional[Dict[str, str]] = None,
        limit: int = 100,
        env: str = "main",
    ) -> Dict[str, Any]:
        """Answer a business question with governed measures, on main (published data). env (uat, dev, a
        feature) previews the same measures on that environment's data, to check a change: never report those
        numbers as the business's. Members are names from
        list_metrics, such as "orders.revenue" or "customers.country" (a measure can be grouped by the
        dimensions of the cubes its cube joins). filters: [{"member": "orders.currency", "operator": "equals",
        "values": ["USD"]}]. time_range: {"dimension": "orders.order_date", "date_range": ["2025-01-01",
        "2025-12-31"], "granularity": "month"} (date_range and granularity optional). order: {"orders.revenue":
        "desc"}. limit: at most 1000 rows; "truncated" says whether more rows exist. Revenue measures count
        completed orders only, in each order's currency: group or filter by currency before adding amounts."""
        return platform.query_metric(measures, dimensions or [], filters or [], time_range, order, limit, env)

    for tool in (
        list_environments,
        list_datasets,
        describe_dataset,
        list_runs,
        get_run_status,
        get_asset_checks,
        get_table_history,
        get_environment_health,
        diagnose_run,
        list_incidents,
        compare_data,
        list_branches,
        get_lineage,
        query,
        run_quality_check,
        get_rejections,
        inspect_source_file,
        get_ingestion_status,
        get_change_policy,
        locate_source,
        list_docs,
        read_doc,
        search_docs,
        list_metrics,
        query_metric,
    ):
        server.add_tool(_safe(tool), name=tool.__name__, annotations=READ_ONLY, meta={"novalake/tier": PERMISSION_TIER})
    return server


def transport_security(port: int, hosts: List[str]) -> TransportSecuritySettings:
    """Accept requests addressed to the local names only (DNS rebinding protection stays on)."""
    allowed = [f"{host}:{port}" for host in hosts] + list(hosts)
    origins = [f"http://{host}:{port}" for host in hosts]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=allowed, allowed_origins=origins)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="NovaLake platform MCP server (read-only tools).")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default=os.getenv("NOVALAKE_MCP_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("NOVALAKE_MCP_PORT", DEFAULT_PORT)))
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    server = build_server()
    if args.transport == "stdio":
        server.run("stdio")
    else:
        hosts = os.getenv("NOVALAKE_MCP_ALLOWED_HOSTS", "localhost,127.0.0.1,mcp").split(",")
        server.run(
            "streamable-http",
            host=args.host,
            port=args.port,
            stateless_http=True,
            json_response=True,
            transport_security=transport_security(args.port, [h.strip() for h in hosts if h.strip()]),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
