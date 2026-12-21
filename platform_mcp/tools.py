"""The NovaLake read-only tools (ADR-018), as plain Python so tests can call them without MCP.

Every tool reads; none writes. They answer the questions an operator asks about a failed or
suspicious run: what should exist (contract, registry), what happened (Dagster runs, checks, step
errors), where data came from (OpenLineage in Marquez), what a run left behind (Nessie branches,
quarantine), and what the data looks like now (DuckDB, read-only). Business questions (revenue, orders,
rates) go through the governed measures of the semantic layer (Cube, Module 10): ``list_metrics`` and
``query_metric``.

The platform's documentation (Module 11 phase 7) is read the same way: ``list_docs``, ``read_doc``, and
``search_docs`` serve the Markdown pages of an environment's tree, which the console shows as a wiki.

``platform_mcp.server`` registers these methods as MCP tools.
"""

import csv
import itertools
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from core import cdc, semantic
from core.catalog import RUN_BRANCH_PREFIX, NessieBranches, run_branch_name
from core.config import DEFAULT_BRANCH, PROJECT_ROOT, QUARANTINE_NAMESPACE, resolve_raw_dir
from core.contracts import ENTITY, MODEL_TABLE, Contract, Dataset, load_contract
from core.environments import environments_dir, load_environments
from core.environments import resolve as resolve_environment
from core.governance import change_policy
from core.pipeline import JOBS, tables
from core.semantic import CubeClient
from platform_mcp import compare, diagnosis, docs, health, sources
from platform_mcp.clients import PARTITION_TAG, RAW_NAMESPACE, DagsterClient, MarquezClient
from platform_mcp.readonly_sql import QueryResult, run_query

RAW_DIR_TAG = "novalake/raw_dir"
PIPELINE_JOB = "novalake_pipeline"
BACKUP_JOB = "novalake_backup"  # platform_ops.backup.BACKUP_JOB, in the host's novalake_ops location
EVAL_JOB_NAME = "novalake_eval"
WORKSPACE_TAG = "novalake/workspace"
AGENT_BRANCH_PREFIX = "agent/"
KIND_TAG = "novalake/kind"
OPS_KIND = "ops"
OPS_ENVIRONMENT = "platform"
WORKSPACE_RUN_SCAN = 50
# Production's runs are filtered after reading (see PlatformTools._runs): read this many times more, up to a cap.
PRODUCTION_RUN_FACTOR = 5
RUN_SCAN_LIMIT = 200
HISTORY_LIMIT = 60
HISTORY_SCAN = 200
# The assets a run materializes only when it merged into its environment (before environments: catalog/main).
PUBLISH_ASSETS = ("catalog/publish", "catalog/main")
# list_incidents (Module 12): how many of an environment's newest pipeline runs it groups into incidents.
INCIDENT_RUN_SCAN = 30
SOURCE_SAMPLE_ROWS = 3
REJECTION_SAMPLES = 5
# query_metric (Module 10): Cube's time granularities and filter operators, and the largest answer it returns.
METRIC_ROW_LIMIT = 1000
METRIC_GRANULARITIES = ("day", "week", "month", "quarter", "year")
METRIC_FILTER_OPERATORS = (
    "equals", "notEquals", "contains", "notContains", "gt", "gte", "lt", "lte", "set", "notSet",
    "inDateRange", "notInDateRange", "beforeDate", "afterDate",
)

QueryRunner = Callable[..., QueryResult]

# Contract (Spark) types as DuckDB reports them for Iceberg tables.
DUCKDB_TYPES = {
    "string": "VARCHAR",
    "int": "INTEGER",
    "bigint": "BIGINT",
    "double": "DOUBLE",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "timestamp": "TIMESTAMP WITH TIME ZONE",
}


def duckdb_type(contract_type: str) -> str:
    return DUCKDB_TYPES.get(contract_type, contract_type.upper())


def _identifier(table: str) -> str:
    """``silver.orders`` -> ``novalake.silver.orders``; validated against the registry."""
    parts = table.split(".")
    if len(parts) == 3 and parts[0] == "novalake":
        parts = parts[1:]
    if len(parts) != 2:
        raise ValueError(f"Use <layer>.<table>, for example silver.orders (got {table!r}).")
    known = {spec.key for spec in tables()}
    if ".".join(parts) not in known:
        raise ValueError(f"Unknown table {table!r}. Known tables: {', '.join(sorted(known))}")
    return "novalake." + ".".join(parts)


def _number(value: Any) -> Any:
    """Cube returns measure values as strings; agents compare numbers."""
    if not isinstance(value, str):
        return value
    try:
        number = float(value)
    except ValueError:
        return value
    return int(number) if number.is_integer() and "." not in value else number


def downstream_tables(dataset: str) -> List[str]:
    """The tables built from an entity's Bronze table, from the pipeline registry ("all": every table built from
    a source)."""
    if not dataset:
        return []
    reached = {f"bronze.{name}" for name in ([dataset] if dataset != diagnosis.ALL_DATASETS else _entity_names())}
    changed = True
    while changed:
        changed = False
        for job in JOBS:
            if reached.intersection(job.reads):
                for table in job.writes:
                    if table.key not in reached:
                        reached.add(table.key)
                        changed = True
    return sorted(key for key in reached if not key.startswith("bronze."))


def _entity_names() -> List[str]:
    return list(load_contract().entities)


def _run_environment(run: Dict[str, Any]) -> str:
    """A run's environment: its partition (ADR-024). Runs from before environments ran on main. A console action
    (job novalake_ops) runs on no environment's data: it reports the platform."""
    tags = run.get("tags", {})
    if tags.get(KIND_TAG) == OPS_KIND:
        return OPS_ENVIRONMENT
    return tags.get(PARTITION_TAG) or DEFAULT_BRANCH


def _scalar_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Keep what helps a diagnosis (counts, reasons, refs); drop schemas and other bulky entries."""
    kept = {}
    for key, value in metadata.items():
        if key.startswith("dagster/"):
            continue
        if isinstance(value, (str, int, float, bool)) or key in ("rejections_by_reason", "missing_columns",
                                                                  "unexpected_columns", "type_mismatches"):
            kept[key] = value
    return kept


class PlatformTools:
    def __init__(
        self,
        dagster: Optional[DagsterClient] = None,
        marquez: Optional[MarquezClient] = None,
        nessie: Optional[NessieBranches] = None,
        query_runner: Optional[QueryRunner] = None,
        contract: Optional[Contract] = None,
        cdc_probe: Optional[cdc.CdcProbe] = None,
        cube: Optional[CubeClient] = None,
        connect_refs: Optional[Callable[[Dict[str, str]], Any]] = None,
    ) -> None:
        self.dagster = dagster or DagsterClient()
        self.marquez = marquez or MarquezClient()
        self.nessie = nessie or NessieBranches()
        self._query = query_runner or run_query
        self.contract = contract or load_contract()
        self.cdc = cdc_probe or cdc.CdcProbe()
        self.cube = cube or CubeClient(timeout_seconds=120)
        self._connect_refs = connect_refs

    # --- What should exist -------------------------------------------------------------------

    def list_datasets(self) -> Dict[str, Any]:
        """Every dataset in the data contract with its tables, version, and owner: source entities, Gold data
        products, and the dimensional model's facts and dimensions (kind ``model_table``, ADR-022)."""
        datasets = []
        sections = (self.contract.entities, self.contract.data_products, self.contract.model)
        for dataset in [table for section in sections for table in section.values()]:
            datasets.append(
                {
                    "name": dataset.name,
                    "kind": dataset.kind,
                    "version": dataset.version,
                    "owner": dataset.owner,
                    "description": dataset.description,
                    "tables": self._tables_for(dataset),
                }
            )
        return {"datasets": datasets}

    # --- How a change happens --------------------------------------------------------------------

    def get_change_policy(self, target: str) -> Dict[str, Any]:
        """Who decides a change and what it needs (ADR-021, governance/framework.yaml).

        ``target`` is a repository path (``transformations/silver_to_gold/daily_revenue.py``; new files are
        classified by pattern) or a change id (``add_entity_column``, ``tighten_constraint``, ...). The answer
        has the item type, its decision level (L0 observe to L4 architecture) and owner, what must change in
        the same pull request, the version bump, what enforces it, and the actions no level allows.
        """
        return change_policy(target)

    # --- The documentation ---------------------------------------------------------------------

    @staticmethod
    def _doc_tree(env: str) -> Tuple[docs.DocTree, Dict[str, Any]]:
        """The documentation of an environment: its worktree (main, uat, dev, or a feature), or the project checkout
        when the worktree is missing, said in the answer."""
        environment = resolve_environment(env)
        worktree = environments_dir() / environment.directory
        if (worktree / docs.DOCS_DIR).is_dir():
            root, tree = worktree, "worktree"
        else:
            root, tree = PROJECT_ROOT, "checkout"
        source = {
            "environment": environment.name,
            "tree": tree,
            "tree_directory": environment.directory if tree == "worktree" else None,
            "commit": docs.tree_commit(root, PROJECT_ROOT),
        }
        if tree == "checkout":
            source["note"] = (
                f"{environment.name} has no worktree here; this is the project checkout's documentation, "
                "which can differ from the environment's."
            )
        return docs.DocTree(root), source

    def list_docs(self, env: str = DEFAULT_BRANCH) -> Dict[str, Any]:
        """The platform's documentation in one environment, as a wiki: the page tree (README.md first, then the
        pages under docs/ by folder and .order), each page's path, title, and ## headings. Also which tree was read
        (the environment's worktree, or the project checkout when it is missing) and its commit."""
        tree, source = self._doc_tree(env)
        return {**source, "pages": [page.as_dict() for page in tree.tree()]}

    def read_doc(self, path: str, env: str = DEFAULT_BRANCH) -> Dict[str, Any]:
        """One documentation page as Markdown (README.md or docs/<...>.md), with its title and ## headings; or one
        image under docs/ (svg, png, gif, jpg) as base64 with its media type. Paths outside docs/ are refused."""
        tree, source = self._doc_tree(env)
        return {**source, **tree.read(path)}

    def search_docs(self, query: str, env: str = DEFAULT_BRANCH, limit: int = docs.SEARCH_LIMIT) -> Dict[str, Any]:
        """Documentation pages that contain every word of the query, best first (words in the title, then in a
        heading, then in the text), each with the heading of the matching section and an excerpt."""
        tree, source = self._doc_tree(env)
        return {**source, "query": query, "results": tree.search(query, limit)}

    def locate_source(self, target: str, env: str = DEFAULT_BRANCH) -> Dict[str, Any]:
        """Where a detail is defined, to change it (ADR-024): the files and lines that own a table
        (``silver.orders``), one of its checks (``gold.daily_revenue#not_empty``), or a measure
        (``orders.revenue``), and the change policy of the first file (level, what changes together).

        In a feature (``feature/<name>``) the files are its worktree's. In an environment (main, uat, dev) they are
        the project checkout's: environment worktrees follow their branch and are not edited; a change reaches an
        environment through a feature or a branch and a pull request."""
        environment = resolve_environment(env)
        if environment.is_feature:
            root, tree = environments_dir() / environment.directory, "feature_worktree"
            if not root.is_dir():
                raise ValueError(f"The feature {environment.name} has no worktree here ({root})")
        else:
            root, tree = PROJECT_ROOT, "checkout"
        files = sources.locate(root, target)
        if not files:
            raise ValueError(f"No file defines {target} in the {tree.replace('_', ' ')}")
        policy = change_policy(files[0].path)
        return {
            "target": target,
            "environment": environment.name,
            "tree": tree,
            "tree_directory": environment.directory if environment.is_feature else None,
            "files": [file.as_dict() for file in files],
            "item": {"type": policy["item"]["type"], "name": policy["item"]["name"],
                     "level": policy["item"]["level"]["id"]},
            "changes": [
                {"id": change["id"], "title": change["title"], "level": change["level"]["id"],
                 "together": change["together"]}
                for change in policy["changes"]
            ],
        }

    def _tables_for(self, dataset: Dataset) -> List[str]:
        return [spec.key for spec in tables() if spec.name == dataset.name]

    def describe_dataset(self, name: str) -> Dict[str, Any]:
        """Contract and pipeline facts for one dataset: columns and constraints, keys, freshness,
        the tables that hold it, their checks, and the job that writes each table."""
        dataset = self.contract.dataset(name)
        writers = {table.key: job for job in JOBS for table in job.writes}
        table_details = []
        for spec in tables():
            if spec.name != dataset.name:
                continue
            job = writers[spec.key]
            table_details.append(
                {
                    "table": spec.key,
                    "job": job.name,
                    "script": job.script,
                    "reads": list(job.reads),
                    "checks": [
                        {"name": check.name, "severity": check.severity, "description": check.description}
                        for check in spec.checks
                    ],
                }
            )
        return {
            "name": dataset.name,
            "kind": dataset.kind,
            "version": dataset.version,
            "owner": dataset.owner,
            "description": dataset.description,
            "source_file": dataset.file_path,
            "key" if dataset.kind == ENTITY else "grain": list(dataset.key),
            "unique_keys": [list(columns) for columns in dataset.unique_keys],
            "foreign_keys": [
                {
                    "column": fk.column,
                    "references": f"{fk.entity}.{fk.ref_column}",
                    # Entities enforce a key with a Silver rule; model relationships with a table check.
                    "reference_rule" if dataset.kind != MODEL_TABLE else "reference_check": (
                        fk.rule_name if dataset.kind != MODEL_TABLE else f"{fk.column}_in_{fk.entity}"
                    ),
                }
                for fk in dataset.foreign_keys
            ],
            "freshness_hours": {
                "warn_after": dataset.freshness.warn_after_hours,
                "fail_after": dataset.freshness.fail_after_hours,
            },
            "columns": [
                {
                    "name": column.name,
                    "type": column.type,
                    "nullable": column.nullable,
                    "rules": [rule.name for rule in column.rules()],
                    **{
                        key: value
                        for key, value in (
                            ("pattern", column.pattern),
                            ("allowed_values", list(column.allowed_values) if column.allowed_values else None),
                            ("minimum", column.minimum),
                            ("exclusive_minimum", column.exclusive_minimum),
                            ("maximum", column.maximum),
                        )
                        if value is not None
                    },
                }
                for column in dataset.columns
            ],
            "tables": table_details,
        }

    # --- Environments (ADR-024) ----------------------------------------------------------------

    def list_environments(self) -> Dict[str, Any]:
        """The environments (main, uat, dev) and the features that exist as Nessie branches: for each its git and
        Nessie branch, where it is promoted from, its schedule and lineage namespace, whether its data branch
        exists, and its latest pipeline run."""
        environments = load_environments()
        branches = {branch.name: branch.hash for branch in self.nessie.list()}
        features = sorted(name for name in branches if name.startswith(environments.feature_prefix))
        base = environments.get(environments.features_created_from)
        entries = []
        for environment in [*environments.environments, *(environments.feature(name) for name in features)]:
            runs = self._runs(1, PIPELINE_JOB, environment.name)
            extra: Dict[str, Any] = {}
            if environment.is_feature:
                # The feature's data against the environment it came from: the tables its runs changed.
                extra = {
                    "created_from": base.name,
                    "changed_tables": self.nessie.changed_tables(environment.nessie_branch, target=base.nessie_branch),
                }
            entries.append({
                "name": environment.name,
                "kind": environment.kind,
                "production": environment.is_production,
                "description": environment.description,
                "git_branch": environment.git_branch,
                "nessie_branch": environment.nessie_branch,
                "nessie_hash": branches.get(environment.nessie_branch),
                "promoted_from": environment.promoted_from,
                "schedule": environment.schedule,
                "lineage_namespace": environment.lineage_namespace,
                "latest_run": runs[0] if runs else None,
                **extra,
            })
        return {
            "production": environments.production().name,
            "features": {"prefix": environments.feature_prefix, "created_from": environments.features_created_from},
            "environments": entries,
            "agent_workspaces": self._agent_workspaces(),
        }

    def get_environment_health(self, env: str = DEFAULT_BRANCH) -> Dict[str, Any]:
        """Whether an environment can be trusted now (ADR-025): the age of its last publish against the contract's
        freshness (fresh, due, stale, never_published; unscheduled for environments that run on demand, which are
        never stale), its last pipeline run, its schedule, and the change feed. ``problems`` lists what needs a
        person, each with a severity (fail or warn); ``trusted`` is false when the data is past its limit or a
        problem fails. Each part that cannot be read becomes a problem instead of failing the call."""
        environment = resolve_environment(env)
        datasets = [*self.contract.entities.values(), *self.contract.data_products.values(), *self.contract.model.values()]
        errors: Dict[str, str] = {}
        last_publish, last_run = None, None
        try:
            last_publish = self._last_publish(environment.name)
            runs = self._runs(1, PIPELINE_JOB, environment.name)
            if runs:
                run = runs[0]
                last_run = {"run_id": run["run_id"], "status": run["status"], "end_time": run.get("end_time"),
                            "published": bool(last_publish and last_publish["run_id"] == run["run_id"])}
        except Exception as error:  # noqa: BLE001 - reported as a problem
            errors["dagster"] = str(error)[:300]
        schedule: Optional[Dict[str, Any]] = None
        if environment.schedule_name:
            try:
                schedule = self.dagster.schedule(environment.schedule_name)
            except Exception as error:  # noqa: BLE001
                schedule = {"error": str(error)[:300]}
        try:
            connector: Dict[str, Any] = self.cdc.connector().summary()
        except cdc.CdcError as error:
            connector = {"state": "UNREACHABLE", "error": str(error)}
        try:
            slot = self.cdc.slot() or {"slot": cdc.SLOT_NAME, "exists": False}
        except Exception as error:  # noqa: BLE001
            slot = {"error": f"{type(error).__name__}: {error}"}
        backup: Optional[Dict[str, Any]] = None
        if environment.is_production:
            try:
                done = [run for run in self.dagster.runs(limit=10, job=BACKUP_JOB) if run["status"] == "SUCCESS"]
                backup = {"time": done[0]["end_time"], "run_id": done[0]["run_id"],
                          "verified": done[0].get("tags", {}).get("novalake/backup_verified") == "true"} if done else {}
            except Exception as error:  # noqa: BLE001
                backup = {"error": str(error)[:200]}
        return health.assess(health.Facts(
            environment=environment.name,
            production=environment.is_production,
            scheduled=bool(environment.schedule),
            now=time.time(),
            warn_after_hours=min(d.freshness.warn_after_hours for d in datasets),
            fail_after_hours=min(d.freshness.fail_after_hours for d in datasets),
            last_publish=last_publish,
            last_run=last_run,
            schedule=schedule,
            connector=connector,
            slot=slot,
            errors=errors,
            backup=backup,
        ))

    def _last_publish(self, environment: str) -> Optional[Dict[str, Any]]:
        """The environment's newest publish: the publish asset's materialization in its partition. Before
        environments, ``catalog/main`` had no partition and published into main."""
        production = resolve_environment(environment).is_production
        latest = None
        for asset in PUBLISH_ASSETS:
            for item in self.dagster.materializations(asset, HISTORY_SCAN):
                if item.get("partition") == environment or (production and not item.get("partition")):
                    if latest is None or item["timestamp"] > latest["time"]:
                        latest = {"time": item["timestamp"], "run_id": item["run_id"]}
                    break
        return latest

    def _agent_workspaces(self) -> List[Dict[str, Any]]:
        """Agent workspaces (ADR-020) as features owned by an agent: each workspace that validated recently, its
        git branch (agent/<id>), and its latest validation run (never published)."""
        latest: Dict[str, Dict[str, Any]] = {}
        for run in self.dagster.runs(limit=WORKSPACE_RUN_SCAN, job=EVAL_JOB_NAME):
            workspace = run.get("tags", {}).get(WORKSPACE_TAG)
            if workspace and workspace not in latest:
                latest[workspace] = run
        return [
            {"id": workspace, "owner": "agent", "git_branch": f"{AGENT_BRANCH_PREFIX}{workspace}", "latest_run": run}
            for workspace, run in latest.items()
        ]

    # --- What happened -----------------------------------------------------------------------

    def _runs(self, limit: int, job: str = "", env: str = "") -> List[Dict[str, Any]]:
        """Newest runs, of one environment when ``env`` is given. Production's runs from before environments
        have no partition tag, so production is filtered after reading (from a few more runs) instead of by tag."""
        if not env:
            return self.dagster.runs(limit=limit, job=job)
        environment = resolve_environment(env)
        if not environment.is_production:
            return self.dagster.runs(limit=limit, job=job, tags={PARTITION_TAG: environment.name})
        runs = self.dagster.runs(limit=min(limit * PRODUCTION_RUN_FACTOR, RUN_SCAN_LIMIT), job=job)
        return [run for run in runs if _run_environment(run) == environment.name][:limit]

    def list_runs(self, limit: int = 10, job: str = "", env: str = "") -> Dict[str, Any]:
        """Recent Dagster runs, newest first; ``env`` keeps the runs of one environment."""
        runs = self._runs(max(1, min(limit, 50)), job, env)
        return {"runs": [{**run, "environment": _run_environment(run)} for run in runs]}

    def get_run_status(self, run_id: str) -> Dict[str, Any]:
        """One run: status, step results, step errors, failed and warning checks, and row counts."""
        run = self.dagster.run(run_id)
        checks = run["checks"]  # with the checks a workspace registry adds (``declared: False``)
        failed_checks = [check for check in checks if not check["passed"]]
        branch = run_branch_name(run["run_id"])
        return {
            "run_id": run["run_id"],
            "job": run["job"],
            "environment": _run_environment(run),
            "status": run["status"],
            "start_time": run["start_time"],
            "end_time": run["end_time"],
            "tags": run["tags"],
            "nessie_branch": branch,
            "nessie_branch_exists": self._branch_exists(branch),
            "steps": run["steps"],
            "step_timings": run.get("step_timings", {}),
            "step_failures": run["step_failures"],
            "error_logs": run["error_logs"],
            "failed_checks": [c for c in failed_checks if c["severity"] == "ERROR"],
            "warning_checks": [c for c in failed_checks if c["severity"] != "ERROR"],
            "passed_check_count": len(checks) - len(failed_checks),
            "materializations": [
                {"asset": item["asset"], "metadata": _scalar_metadata(item["metadata"])}
                for item in run["materializations"]
            ],
        }

    def diagnose_run(self, run_id: str) -> Dict[str, Any]:
        """The cause of a run, from its evidence (Module 12): the platform's rules (``platform_mcp/diagnosis.py``,
        the evaluations' baseline) over ``get_run_status`` and, when quarantine is the only evidence,
        ``get_rejections``. With the tables downstream of the dataset where it started. A cause the rules do not
        recognize is ``unknown`` (``known`` false), with the evidence: never a guess."""
        status = self.get_run_status(run_id)
        environment = resolve_environment(status["environment"]) if status["environment"] in self._environment_names() else None
        ref = status["nessie_branch"] if status["nessie_branch_exists"] else (environment.nessie_branch if environment else DEFAULT_BRANCH)
        rejections: Dict[str, Dict[str, Any]] = {}
        for entity in diagnosis.rejections_needed(status):
            try:
                rejections[entity] = self.get_rejections(entity, ref)
            except Exception as error:  # noqa: BLE001 - the diagnosis says what it could not read
                rejections[entity] = {"entity": entity, "error": str(error)[:200]}
        found = diagnosis.diagnose(status, rejections)
        found["downstream"] = downstream_tables(found["dataset"])
        found["end_time"] = status.get("end_time")
        return found

    def _environment_names(self) -> List[str]:
        return [environment.name for environment in load_environments().environments]

    def list_incidents(self, env: str = DEFAULT_BRANCH) -> Dict[str, Any]:
        """An environment's incidents, newest first (Module 12). An incident opens with the first pipeline run
        that did not publish and closes with the next successful one; failed runs in a row with the same cause are
        one incident. Each has its cause (``diagnose_run``), the runs it spans, when it started and ended, and
        whether it is still open. Derived from the newest pipeline runs, not stored."""
        environment = resolve_environment(env)
        runs = list(reversed(self._runs(INCIDENT_RUN_SCAN, PIPELINE_JOB, environment.name)))
        diagnoses = {run["run_id"]: self.diagnose_run(run["run_id"])
                     for run in runs if run["status"] in ("FAILURE", "CANCELED")}
        found = diagnosis.incidents(runs, diagnoses)
        for incident in found:
            incident["downstream"] = downstream_tables(incident["dataset"])
        return {"environment": environment.name, "runs_read": len(runs),
                "open": [i for i in found if i["open"]], "closed": [i for i in found if not i["open"]]}

    def _side(self, name: str) -> Dict[str, str]:
        """A side of a comparison: an environment (its branch), a branch, ``<branch>@<hash>``, or ``<branch>~<n>``,
        the branch n commits back (``main~1``: main before its latest publish)."""
        name = name.strip()
        if name in self._environment_names():
            return {"name": name, "ref": resolve_environment(name).nessie_branch}
        branch, tilde, back = name.partition("~")
        if tilde:
            if not back.isdigit():
                raise ValueError(f"{name!r}: write <branch>~<number of commits back>, such as main~1")
            history = self.nessie.history(branch, int(back) + 1)
            if len(history) <= int(back):
                raise ValueError(f"{branch} has only {len(history)} commits")
            return {"name": name, "ref": f"{branch}@{history[int(back)]['hash']}", "commit_time": history[int(back)]["time"]}
        return {"name": name, "ref": name}

    def _consumed_offsets(self, ref: str) -> Dict[str, Optional[Dict[str, int]]]:
        consumed: Dict[str, Optional[Dict[str, int]]] = {}
        for entity in self.contract.entities:
            try:
                properties = self.cdc.properties("bronze", entity, ref)
            except cdc.CdcError:
                consumed[entity] = None
                continue
            offsets = cdc.decode_offsets(properties.get(cdc.OFFSETS_PROPERTY), cdc.topic(entity))
            consumed[entity] = {str(p): o for p, o in offsets.items()} if offsets is not None else None
        return consumed

    def compare_data(self, table: str = "", base: str = DEFAULT_BRANCH, other: str = "dev") -> Dict[str, Any]:
        """What changes in the data between two sides (Module 12): environments (main, dev), branches, a past
        commit (``main@<hash>``, or ``main~1`` for main before its latest publish).

        Without ``table``: every Gold data product and model table, each same or different, with its row counts.
        With ``table`` (``gold.daily_revenue``): the columns added, removed, and retyped; the rows added, removed,
        and changed, matched by the contract's key; how many rows changed per column; the totals of numeric
        columns on both sides; and a sample of changed rows with old and new values. Technical columns (``_``) are
        left out. ``feed`` says first whether the sides loaded different change events: then a difference can
        come from new data, not from code."""
        sides = {compare.BASE: self._side(base), compare.OTHER: self._side(other)}
        if table:
            identifier = _identifier(table)
            layer, name = identifier.split(".")[1:]
            targets = [(layer, name, self.contract.dataset(name).key)]
        else:
            targets = [*(("gold", d.name, d.key) for d in self.contract.data_products.values()),
                       *(("model", d.name, d.key) for d in self.contract.model.values())]
        from core.duck import connect_refs

        connection = (self._connect_refs or connect_refs)({alias: side["ref"] for alias, side in sides.items()})
        try:
            tables = [compare.compare_table(connection, layer, name, key, compare.SAMPLE_ROWS if table else 0)
                      for layer, name, key in targets]
        finally:
            connection.close()
        feed = compare.feed_difference(self._consumed_offsets(sides[compare.BASE]["ref"]),
                                       self._consumed_offsets(sides[compare.OTHER]["ref"]))
        return {
            "base": sides[compare.BASE],
            "other": sides[compare.OTHER],
            "feed": {"same": not feed, "entities": feed,
                     "note": "" if not feed else "The sides loaded different change events: a difference may come "
                                                 "from new data, not from code."},
            "tables": tables,
            "different": [t["table"] for t in tables if not t["same"]],
        }

    def get_table_history(self, table: str, env: str = DEFAULT_BRANCH, limit: int = 30) -> Dict[str, Any]:
        """A table's history in one environment, newest first: each pipeline run that wrote it, when, its row
        count, and whether the run published into the environment (a run whose blocking check failed wrote its
        own branch only). With the contract's freshness, in hours, for the gaps between publishes."""
        identifier = _identifier(table)
        layer, name = identifier.split(".")[1:]
        dataset = self.contract.dataset(name)
        environment = resolve_environment(env)
        limit = max(1, min(int(limit), HISTORY_LIMIT))
        written = self.dagster.materializations(f"{layer}/{name}", HISTORY_SCAN)
        runs = {run["run_id"]: run for run in self.dagster.runs(
            limit=len(written) or 1, run_ids=sorted({item["run_id"] for item in written}))} if written else {}
        published = {item["run_id"] for asset in PUBLISH_ASSETS for item in self.dagster.materializations(asset, HISTORY_SCAN)}
        entries = []
        for item in written:
            run = runs.get(item["run_id"])
            if run is None or run["job"] != PIPELINE_JOB or _run_environment(run) != environment.name:
                continue
            entries.append({
                "time": item["timestamp"],
                "run_id": item["run_id"],
                "run_status": run["status"],
                "row_count": item["metadata"].get("row_count"),
                "published": item["run_id"] in published,
            })
            if len(entries) == limit:
                break
        return {
            "table": identifier,
            "environment": environment.name,
            "entries": entries,
            "freshness_hours": {"warn_after": dataset.freshness.warn_after_hours,
                                "fail_after": dataset.freshness.fail_after_hours},
        }

    def _branch_exists(self, branch: str) -> bool:
        return any(existing.name == branch for existing in self.nessie.list())

    def get_asset_checks(self, table: str, run_id: str = "", env: str = "") -> Dict[str, Any]:
        """Check results for one table (``silver.orders``) in a run (default: its latest run, in ``env`` if
        given)."""
        asset = _identifier(table).removeprefix("novalake.").replace(".", "/")
        candidates = [run_id] if run_id else [run["run_id"] for run in self._runs(10, env=env)]
        for candidate in candidates:
            run = self.dagster.run(candidate)
            checks = [check for check in run["checks"] if check["asset"] == asset]
            if checks or run_id:
                return {"run_id": run["run_id"], "run_status": run["status"], "table": table, "checks": checks}
        return {"table": table, "checks": [], "note": "No recent run evaluated checks on this table."}

    def list_branches(self) -> Dict[str, Any]:
        """Nessie branches. main is published production data; each environment (uat, dev) and feature has its
        own branch; failed or unpublished runs keep their run-<id> branch."""
        environments = load_environments()
        branches = []
        for branch in self.nessie.list():
            entry: Dict[str, Any] = {"name": branch.name, "hash": branch.hash}
            environment = environments.of_branch(branch.name)
            if environment is not None:
                entry["environment"] = environment.name
                entry["kind"] = environment.kind
            elif branch.name.startswith(RUN_BRANCH_PREFIX):
                entry["kind"] = "run"
                entry["changed_tables"] = self.nessie.changed_tables(branch.name)
            else:
                entry["kind"] = "other"
            branches.append(entry)
        return {"default_branch": DEFAULT_BRANCH, "branches": branches}

    def get_lineage(self, dataset: str, depth: int = 10, env: str = DEFAULT_BRANCH) -> Dict[str, Any]:
        """Upstream and downstream of a table (``gold.daily_revenue``) or raw file (``data/raw/orders.csv``),
        from the OpenLineage events in Marquez, in the environment's lineage namespace: everything reachable, and
        the direct neighbors (one job away: what the job that writes it reads, what jobs that read it write)."""
        environment = resolve_environment(env)
        namespace = RAW_NAMESPACE if dataset.endswith(".csv") else environment.lineage_namespace
        node_id = f"dataset:{namespace}:{dataset}"
        graph = self.marquez.lineage(dataset, depth=max(1, min(depth, 30)), namespace=namespace).get("graph", [])
        parents: Dict[str, List[str]] = {}
        children: Dict[str, List[str]] = {}
        for node in graph:
            for edge in node.get("inEdges", []):
                parents.setdefault(edge["destination"], []).append(edge["origin"])
                children.setdefault(edge["origin"], []).append(edge["destination"])
        return {
            "dataset": dataset,
            "environment": environment.name,
            "upstream": self._walk(node_id, parents),
            "downstream": self._walk(node_id, children),
            "direct": {"upstream": self._one_job_away(node_id, parents),
                       "downstream": self._one_job_away(node_id, children)},
        }

    @staticmethod
    def _one_job_away(start: str, edges: Dict[str, List[str]]) -> List[str]:
        """Datasets one job away from ``start``: dataset -> job -> dataset."""
        found = {dataset for job in edges.get(start, []) if job.startswith("job:")
                 for dataset in edges.get(job, []) if dataset.startswith("dataset:")}
        return sorted(node.split(":", 2)[2] for node in found)

    @staticmethod
    def _walk(start: str, edges: Dict[str, List[str]]) -> Dict[str, List[str]]:
        seen, frontier = set(), [start]
        while frontier:
            current = frontier.pop()
            for nxt in edges.get(current, []):
                if nxt not in seen:
                    seen.add(nxt)
                    frontier.append(nxt)
        datasets = sorted(node.split(":", 2)[2] for node in seen if node.startswith("dataset:"))
        jobs = sorted(node.split(":", 2)[2] for node in seen if node.startswith("job:"))
        return {"datasets": datasets, "jobs": jobs}

    # --- What the data looks like ------------------------------------------------------------

    def query(self, sql: str, ref: str = DEFAULT_BRANCH, limit: int = 100) -> Dict[str, Any]:
        """Run one read-only SELECT with DuckDB on a Nessie ref (main or a run-<id> branch)."""
        result = self._query(sql, ref=ref, limit=limit)
        return {"ref": ref, "columns": result.columns, "rows": result.rows, "truncated": result.truncated}

    def run_quality_check(self, table: str, ref: str = DEFAULT_BRANCH) -> Dict[str, Any]:
        """Re-check a table on any ref against its contract, without Spark: row count, columns and
        types, key uniqueness, and NULLs in non-nullable columns (quarantine: rejection counts)."""
        identifier = _identifier(table)
        layer, name = identifier.split(".")[1:]
        dataset = self.contract.dataset(name)
        checks: List[Dict[str, Any]] = []

        rows = self._query(f"SELECT count(*) FROM {identifier}", ref=ref).rows[0][0]
        checks.append({"check": "not_empty", "passed": rows > 0, "row_count": rows})

        described = self._query(f"DESCRIBE {identifier}", ref=ref, limit=500)
        actual = {row[0]: str(row[1]) for row in described.rows if not str(row[0]).startswith("_")}
        if layer == QUARANTINE_NAMESPACE:
            reasons = self._query(
                f"SELECT reason, count(*) AS row_count FROM (SELECT unnest(_rejection_reasons) AS reason "
                f"FROM {identifier}) GROUP BY reason ORDER BY row_count DESC",
                ref=ref,
            ).rows
            checks.append({"check": "no_rejected_rows", "passed": rows == 0, "rejections_by_reason": dict(reasons)})
            return {"table": table, "ref": ref, "checks": checks}

        expected = {column.name: ("VARCHAR" if layer == "bronze" else duckdb_type(column.type)) for column in dataset.columns}
        missing = sorted(set(expected) - set(actual))
        unexpected = sorted(set(actual) - set(expected))
        mismatched = {
            column: {"expected": expected[column], "actual": actual[column]}
            for column in set(expected) & set(actual)
            if layer != "bronze" and actual[column].upper() != expected[column].upper()
        }
        checks.append(
            {
                "check": "matches_contract_columns",
                "passed": not missing and not mismatched,
                "missing_columns": missing,
                "unexpected_columns": unexpected,
                "type_mismatches": mismatched,
            }
        )
        if layer == "bronze" or missing:
            return {"table": table, "ref": ref, "checks": checks}

        key = ", ".join(dataset.key)
        duplicates = self._query(
            f"SELECT count(*) FROM (SELECT {key} FROM {identifier} GROUP BY {key} HAVING count(*) > 1)", ref=ref
        ).rows[0][0]
        checks.append({"check": f"unique_{'_'.join(dataset.key)}", "passed": duplicates == 0, "duplicate_keys": duplicates})

        required = [column.name for column in dataset.columns if not column.nullable]
        if required:
            counts = ", ".join(f"count(*) FILTER (WHERE {column} IS NULL) AS {column}" for column in required)
            null_row = self._query(f"SELECT {counts} FROM {identifier}", ref=ref)
            nulls = {column: value for column, value in zip(null_row.columns, null_row.rows[0]) if value}
            checks.append({"check": "no_nulls_in_required_columns", "passed": not nulls, "null_counts": nulls})
        return {"table": table, "ref": ref, "checks": checks}

    def get_rejections(self, entity: str, ref: str = DEFAULT_BRANCH, samples: int = REJECTION_SAMPLES) -> Dict[str, Any]:
        """Rows Silver rejected for an entity (``novalake.quarantine.<entity>``): counts by rule and samples
        with the original raw record."""
        if entity not in self.contract.entities:
            raise ValueError(f"Unknown entity {entity!r}. Entities: {', '.join(self.contract.entities)}")
        identifier = f"novalake.{QUARANTINE_NAMESPACE}.{entity}"
        total = self._query(f"SELECT count(*) FROM {identifier}", ref=ref).rows[0][0]
        reasons = self._query(
            f"SELECT reason, count(*) AS row_count FROM (SELECT unnest(_rejection_reasons) AS reason "
            f"FROM {identifier}) GROUP BY reason ORDER BY row_count DESC",
            ref=ref,
        ).rows
        sample_rows = self._query(
            f"SELECT _rejection_reasons, _raw_record FROM {identifier} LIMIT {max(0, min(samples, 20))}", ref=ref
        ).rows
        return {
            "entity": entity,
            "ref": ref,
            "rejected_rows": total,
            "rejections_by_reason": dict(reasons),
            "samples": [{"reasons": row[0], "raw_record": row[1]} for row in sample_rows],
        }

    def inspect_source_file(self, entity: str, run_id: str = "") -> Dict[str, Any]:
        """The raw CSV a run read for an entity: whether it exists, its header against the contract,
        its row count, and a few rows. With ``run_id``, uses the run's raw directory tag."""
        if entity not in self.contract.entities:
            raise ValueError(f"Unknown entity {entity!r}. Entities: {', '.join(self.contract.entities)}")
        dataset = self.contract.entities[entity]
        raw_dir = ""
        if run_id:
            raw_dir = self.dagster.run(run_id)["tags"].get(RAW_DIR_TAG, "")
        relative = dataset.file_path if not raw_dir else f"{raw_dir.rstrip('/')}/{dataset.file_path.rsplit('/', 1)[-1]}"
        path = (resolve_raw_dir(raw_dir) / dataset.file_path.rsplit("/", 1)[-1]) if raw_dir else PROJECT_ROOT / dataset.file_path
        report: Dict[str, Any] = {"entity": entity, "path": relative, "exists": path.exists()}
        if not path.exists():
            return report
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.reader(handle)
            header = next(reader, [])
            sample = list(itertools.islice(reader, SOURCE_SAMPLE_ROWS))
            row_count = len(sample) + sum(1 for _ in reader)
        expected = dataset.column_names
        report.update(
            {
                "header": header,
                "row_count": row_count,
                "missing_columns": [column for column in expected if column not in header],
                "unexpected_columns": [column for column in header if column not in expected],
                "sample_rows": [dict(zip(header, row)) for row in sample],
            }
        )
        return report

    # --- Ingestion (Module 8) ----------------------------------------------------------------

    def get_ingestion_status(self, ref: str = DEFAULT_BRANCH) -> Dict[str, Any]:
        """Health of the CDC feed from the operational Postgres into Bronze, for a Nessie branch (default main).

        - connector: the Debezium connector's state and the first line of a failed task's error
          (RUNNING is healthy; PAUSED, FAILED, MISSING, or UNREACHABLE mean Postgres changes are not captured);
        - replication_slot: whether Postgres's slot is active, how much WAL Postgres keeps on disk for it
          (retained_wal_bytes, limited to 2 GB: past it wal_status is lost and the connector needs a new snapshot),
          and how much of it the connector has not confirmed (unconfirmed_wal_bytes: grows while it is down);
        - entities: per table, the Kafka topic's end offset, the offset Bronze consumed on ``ref``, and the
          lag between them (events in Kafka not yet in Bronze: the next pipeline run loads them), plus the
          watermark of incremental Silver.

        Each part reports its own error instead of failing the whole call."""
        report: Dict[str, Any] = {"ref": ref}
        try:
            report["connector"] = self.cdc.connector().summary()
        except cdc.CdcError as error:
            report["connector"] = {"state": "UNREACHABLE", "error": str(error)}
        try:
            report["replication_slot"] = self.cdc.slot() or {"slot": cdc.SLOT_NAME, "exists": False}
        except Exception as error:  # noqa: BLE001 - a database error becomes part of the report
            report["replication_slot"] = {"error": f"{type(error).__name__}: {error}"}
        topics = {entity: cdc.topic(entity) for entity in self.contract.entities}
        try:
            offsets = self.cdc.offsets(topics.values())
        except cdc.CdcError as error:
            offsets, report["kafka_error"] = {}, str(error)
        entities = []
        for entity, topic_name in topics.items():
            row: Dict[str, Any] = {"entity": entity, "topic": topic_name, "topic_exists": topic_name in offsets}
            try:
                bronze = self.cdc.properties("bronze", entity, ref)
                silver = self.cdc.properties("silver", entity, ref)
            except cdc.CdcError as error:
                row["error"] = str(error)
                entities.append(row)
                continue
            consumed = cdc.decode_offsets(bronze.get(cdc.OFFSETS_PROPERTY), topic_name)
            row["bronze_source"] = "cdc" if consumed is not None else ("csv" if bronze else "missing")
            if topic_name in offsets:
                partitions = offsets[topic_name]
                row["end_offsets"] = {str(p): o["end"] for p, o in partitions.items()}
                row["consumed_offsets"] = {str(p): o for p, o in (consumed or {}).items()}
                row["lag_events"] = cdc.lag(consumed, partitions)
            row["silver_watermark"] = silver.get(cdc.WATERMARK_PROPERTY)
            entities.append(row)
        report["entities"] = entities
        report["total_lag_events"] = sum(row.get("lag_events", 0) for row in entities)
        return report

    # --- Business questions: the semantic layer (Module 10, ADR-022) ---------------------------

    def _semantic(self) -> Tuple[Dict[str, semantic.SemanticCube], Dict[str, semantic.SemanticView]]:
        model = semantic.load_semantic_model()
        return model, semantic.load_views()

    def list_metrics(self) -> Dict[str, Any]:
        """The governed measures, the dimensions to group and filter them by, the joins between cubes, and the
        flat views for BI tools, from ``semantic/model``. Measures are defined once (description, owner,
        version) and reconciled with the Gold data products; ``query_metric`` queries them on ``main``."""
        model, views = self._semantic()
        measures, dimensions = [], {}
        for cube in model.values():
            for name, measure in cube.measures.items():
                meta = measure.get("meta", {})
                measures.append({
                    "name": f"{cube.name}.{name}",
                    "description": measure.get("description", ""),
                    "type": measure.get("type"),
                    "owner": meta.get("owner"),
                    "version": str(meta.get("version", "")),
                    "also_in_views": semantic.measure_aliases(views, cube.name, name)[1:],
                })
            dimensions[cube.name] = [
                {"name": f"{cube.name}.{name}", "type": dimension.get("type")}
                for name, dimension in cube.dimensions.items()
                if semantic.resolve_member(model, views, f"{cube.name}.{name}") is not None
            ]
        return {
            "ref": DEFAULT_BRANCH,
            "measures": measures,
            "dimensions": dimensions,
            "joins": {cube.name: [join.cube for join in cube.joins] for cube in model.values()},
            "views": [
                {"name": view.name, "measures": view.measures(model), "members": sorted(view.members)}
                for view in views.values()
            ],
            "time_granularities": list(METRIC_GRANULARITIES),
            "filter_operators": list(METRIC_FILTER_OPERATORS),
        }

    def query_metric(
        self,
        measures: Sequence[str],
        dimensions: Sequence[str] = (),
        filters: Sequence[Dict[str, Any]] = (),
        time_range: Optional[Dict[str, Any]] = None,
        order: Optional[Dict[str, str]] = None,
        limit: int = 100,
        env: str = DEFAULT_BRANCH,
    ) -> Dict[str, Any]:
        """Governed measures grouped by dimensions, through Cube's REST API on ``main`` (published data), or on
        another environment's branch as a preview (``env``: uat, dev, a feature): numbers to check a change
        with, never to report as the business's.

        - measures, dimensions: member names from ``list_metrics`` (``cube.member`` or ``view.member``);
        - filters: ``{"member", "operator", "values"}`` with an operator of ``list_metrics``;
        - time_range: ``{"dimension": a time dimension, "date_range": ["2025-01-01", "2025-12-31"] or "last year",
          "granularity": "day" | "week" | "month" | "quarter" | "year"}`` (each key but dimension optional);
        - order: ``{member: "asc" | "desc"}``; limit: at most ``METRIC_ROW_LIMIT`` rows.

        Returns the Cube query, the rows (measure values as numbers), whether they were truncated, and each
        governed measure's description, owner, and version."""
        model, views = self._semantic()

        def resolve(member: Any, kinds: Sequence[str], role: str) -> Tuple[str, str, str]:
            resolved = semantic.resolve_member(model, views, str(member))
            if resolved is None or resolved[2] not in kinds:
                raise ValueError(f"{member!r} is not a {role}. list_metrics lists the governed measures and dimensions.")
            return resolved

        if isinstance(measures, str):
            measures = [measures]
        if not measures:
            raise ValueError("Ask for at least one measure. list_metrics lists them.")
        if not 1 <= int(limit) <= METRIC_ROW_LIMIT:
            raise ValueError(f"limit must be between 1 and {METRIC_ROW_LIMIT}.")
        governed = {}
        for member in measures:
            cube_name, name, _ = resolve(member, [semantic.MEASURE], "measure")
            measure = model[cube_name].measures[name]
            governed[member] = {
                "measure": f"{cube_name}.{name}",
                "description": measure.get("description", ""),
                "owner": measure.get("meta", {}).get("owner"),
                "version": str(measure.get("meta", {}).get("version", "")),
            }
        for member in dimensions:
            resolve(member, [semantic.DIMENSION, semantic.TIME], "dimension")
        query: Dict[str, Any] = {"measures": list(measures), "dimensions": list(dimensions)}
        if time_range:
            resolve(time_range.get("dimension"), [semantic.TIME], "time dimension")
            time_dimension: Dict[str, Any] = {"dimension": time_range["dimension"]}
            if time_range.get("date_range"):
                time_dimension["dateRange"] = time_range["date_range"]
            granularity = time_range.get("granularity")
            if granularity:
                if granularity not in METRIC_GRANULARITIES:
                    raise ValueError(f"granularity must be one of {', '.join(METRIC_GRANULARITIES)}.")
                time_dimension["granularity"] = granularity
            query["timeDimensions"] = [time_dimension]
        if filters:
            query["filters"] = []
            for item in filters:
                resolve(item.get("member"), [semantic.MEASURE, semantic.DIMENSION, semantic.TIME], "member")
                if item.get("operator") not in METRIC_FILTER_OPERATORS:
                    raise ValueError(f"filter operator must be one of {', '.join(METRIC_FILTER_OPERATORS)}.")
                cube_filter = {"member": item["member"], "operator": item["operator"]}
                if item.get("values") is not None:
                    values = item["values"] if isinstance(item["values"], list) else [item["values"]]
                    cube_filter["values"] = [str(value) for value in values]
                query["filters"].append(cube_filter)
        if order:
            selected = set(measures) | set(dimensions) | ({time_range["dimension"]} if time_range else set())
            for member, direction in order.items():
                if member not in selected or direction not in ("asc", "desc"):
                    raise ValueError("order is {member: 'asc' | 'desc'} over the measures and dimensions of the query.")
            query["order"] = dict(order)
        # One row more than asked tells a complete answer from a truncated one.
        environment = resolve_environment(env)
        load = {**query, "limit": int(limit) + 1}
        if environment.is_production:
            rows = self.cube.load(load, strict=False)
        else:
            rows = self.cube.load(load, strict=False, ref=environment.nessie_branch)
        numeric = set(measures)
        result: Dict[str, Any] = {
            "ref": environment.nessie_branch,
            "environment": environment.name,
            "query": {**query, "limit": int(limit)},
            "rows": [{key: _number(value) if key in numeric else value for key, value in row.items()} for row in rows[: int(limit)]],
            "truncated": len(rows) > int(limit),
            "measures": governed,
        }
        if not environment.is_production:
            result["preview"] = (
                f"Numbers of the environment {environment.name}, not published production data: use them to check "
                "a change, never as the business's figures."
            )
        return result
