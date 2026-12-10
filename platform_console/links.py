"""Deep links into the platform's tools, through the gateway's names (ADR-023 and its spike addendum).

Every console page links here instead of copying a tool: the tool that owns a detail shows it. The formats were
confirmed on the pinned versions (Dagster 1.13, Marquez web 0.51, Superset 6.1, MinIO RELEASE.2025-02-28, Nessie,
Spark 3.5 with ``spark.ui.reverseProxy``). A tool upgrade that changes one is a change here, with its test.
"""

from typing import Optional
from urllib.parse import quote, urlencode, urlparse

from core.config import DEFAULT_BRANCH, gateway_url
from core.environments import load_environments

LINEAGE_NAMESPACE = "novalake"

# Every tool the console links to: route, name, and what a person goes there for.
TOOLS = (
    ("dagster", "Dagster", "Runs, assets, and checks"),
    ("lineage", "Marquez", "Lineage graphs"),
    ("bi", "Superset", "Dashboards"),
    ("storage", "MinIO", "Table files"),
    ("catalog", "Nessie", "Branches and commits"),
    ("spark", "Spark", "Jobs and workers"),
    ("lab", "JupyterLab", "Notebooks (lab profile)"),
)


def _segment(value: str) -> str:
    return quote(value, safe="")


def _table(table: str) -> tuple:
    """``silver.orders`` or ``novalake.silver.orders`` -> (``silver``, ``orders``)."""
    parts = table.split(".")
    if len(parts) == 3 and parts[0] == "novalake":
        parts = parts[1:]
    if len(parts) != 2 or not all(parts):
        raise ValueError(f"Use <layer>.<table>, for example silver.orders (got {table!r})")
    return parts[0], parts[1]


def tool(route: str) -> str:
    """The home page of a tool."""
    return gateway_url(route, "/")


def console(path: str = "/") -> str:
    return gateway_url("console", path)


def dagster_asset(table: str, view: Optional[str] = None) -> str:
    """A table's asset page in Dagster; ``view`` is ``checks``, ``lineage``, or ``events``."""
    layer, name = _table(table)
    query = f"?{urlencode({'view': view})}" if view else ""
    return gateway_url("dagster", f"/assets/{_segment(layer)}/{_segment(name)}{query}")


def dagster_run(run_id: str) -> str:
    return gateway_url("dagster", f"/runs/{_segment(run_id)}")


def dagster_runs() -> str:
    return gateway_url("dagster", "/runs")


def marquez_dataset(table: str) -> str:
    """The lineage graph of a table. The namespace is required: Marquez's dataset list opens on ``default``."""
    layer, name = _table(table)
    return gateway_url("lineage", f"/lineage/dataset/{LINEAGE_NAMESPACE}/{_segment(f'{layer}.{name}')}")


def marquez_job(job: str) -> str:
    """The lineage graph of a job (``novalake_pipeline.silver_orders``)."""
    return gateway_url("lineage", f"/lineage/job/{LINEAGE_NAMESPACE}/{_segment(job)}")


def superset_dashboard(slug: str) -> str:
    return gateway_url("bi", f"/superset/dashboard/{_segment(slug)}/")


def minio_location(location: str) -> str:
    """The MinIO folder of a table, from its location in the catalog (``s3://bucket/warehouse/gold/x_<uuid>``).

    The folder name carries a UUID, so the location must come from the table's metadata, never be guessed."""
    parsed = urlparse(location)
    if parsed.scheme not in ("s3", "s3a") or not parsed.netloc:
        raise ValueError(f"Not an S3 location: {location!r}")
    prefix = parsed.path.strip("/")
    path = f"/browser/{_segment(parsed.netloc)}"
    return gateway_url("storage", f"{path}/{_segment(prefix + '/')}" if prefix else path)


def nessie_tree(branch: str = DEFAULT_BRANCH, namespace: str = "") -> str:
    path = f"/tree/{_segment(branch)}" + (f"/{_segment(namespace)}" if namespace else "")
    return gateway_url("catalog", path)


def nessie_table(table: str, branch: str = DEFAULT_BRANCH) -> str:
    layer, name = _table(table)
    return gateway_url("catalog", f"/content/{_segment(branch)}/{_segment(layer)}/{_segment(name)}")


def nessie_commits(branch: str = DEFAULT_BRANCH) -> str:
    return gateway_url("catalog", f"/commits/{_segment(branch)}/")


def pull_requests(head: str, base: str) -> Optional[str]:
    """The repository's pull requests from one branch into another (promotions, ADR-024); None without a
    repository url in governance/environments.yaml."""
    url = load_environments().repository_url
    if not url:
        return None
    return f"{url}/pulls?{urlencode({'q': f'is:pr head:{head} base:{base}'})}"


def repository_url() -> Optional[str]:
    """The repository's web address (``repository_url`` in governance/environments.yaml), or None."""
    return load_environments().repository_url or None


def repository_file(repository: Optional[str], branch: str, path: str, folder: bool = False) -> Optional[str]:
    """A file (or folder) of the repository on its host, at a branch (the wiki's links to files that are not pages,
    Module 11 phase 7). None without a repository url."""
    if not repository:
        return None
    kind = "tree" if folder else "blob"
    return f"{repository.rstrip('/')}/{kind}/{quote(branch, safe='/')}/{quote(path.strip('/'), safe='/')}"


def repository_history(repository: Optional[str], branch: str, path: str) -> Optional[str]:
    """A file's commits on the repository host, at a branch (the wiki's History link). None without a repository
    url."""
    if not repository:
        return None
    return f"{repository.rstrip('/')}/commits/{quote(branch, safe='/')}/{quote(path, safe='/')}"


def editor(host_path: str, line: int = 1) -> str:
    """Open a file at a line in the person's editor (VS Code's URL handler, ADR-024 phase 6.3). ``host_path`` is
    the file's absolute path on the person's machine."""
    path = host_path.replace("\\", "/")
    if not path.startswith("/"):
        path = "/" + path  # C:/x -> /C:/x
    return f"vscode://file{quote(path, safe='/:')}:{max(1, int(line))}"
