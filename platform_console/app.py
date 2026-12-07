"""The NovaLake console's web application (Module 11, ADR-023): Starlette, Jinja2 templates, and htmx.

Pages are server-rendered. Each page is a shell whose panels load on their own (``hx-get`` on load), so a slow or
stopped service delays or fails only its own panel, and the panel says which service and why. Endpoints are plain
functions (Starlette runs them in its thread pool) because the read tools are synchronous.
"""

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from core.config import GATEWAY_DOMAIN
from platform_console import catalog, health, home, links, operations
from platform_console.read_tier import ReadTier

PACKAGE_DIR = Path(__file__).resolve().parent
SEARCH_RESULT_LIMIT = 25
Crumb = Tuple[str, Optional[str]]

# The sidebar's sections. Each phase of Module 11 adds its pages here.
SECTIONS = (
    ("home", "Home", "/"),
    ("catalog", "Catalog", "/catalog"),
    ("runs", "Runs", "/runs"),
    ("branches", "Branches", "/branches"),
    ("ingestion", "Ingestion", "/ingestion"),
)


def _service_error(error: Exception) -> str:
    message = str(error) or type(error).__name__
    return message if len(message) <= 300 else message[:300] + "…"


def create_app(
    read: Optional[Any] = None,
    check_services: Optional[Callable[[], List[health.Status]]] = None,
) -> Starlette:
    """The console. Tests pass a fake read tier and fake health checks; the service uses the real ones."""
    read = read or ReadTier()
    check_services = check_services or health.check_services
    templates = Jinja2Templates(directory=str(PACKAGE_DIR / "templates"))
    templates.env.globals.update(links=links, tools=links.TOOLS, sections=SECTIONS, domain=GATEWAY_DOMAIN)

    def page(
        request: Request, template: str, section: str, crumbs: List[Crumb], status_code: int = 200, **context: Any
    ) -> Response:
        """A full page. ``crumbs`` are (label, href) pairs after NovaLake; the last one is the page itself."""
        return templates.TemplateResponse(
            request, template, {"section": section, "crumbs": crumbs, **context}, status_code=status_code
        )

    def panel(request: Request, template: str, **context: Any) -> Response:
        return templates.TemplateResponse(request, template, context)

    def panel_error(request: Request, source: str, error: Exception) -> Response:
        return panel(request, "panels/error.html", source=source, message=_service_error(error))

    def not_found_page(request: Request, message: str = "") -> Response:
        return page(
            request, "not_found.html", "", [("Not found", None)], status_code=404, path=request.url.path,
            message=message,
        )

    # --- Pages ---------------------------------------------------------------------------------

    def home_page(request: Request) -> Response:
        return page(request, "home.html", "home", [("Home", None)])

    def search_page(request: Request) -> Response:
        query = request.query_params.get("q", "").strip()
        results: Dict[str, Any] = {"datasets": [], "measures": []}
        error = ""
        if query:
            try:
                results = search(read, query)
            except Exception as exc:  # noqa: BLE001 - the page says what failed
                error = _service_error(exc)
        return page(request, "search.html", "", [("Search", None)], query=query, results=results, error=error)

    def catalog_page(request: Request) -> Response:
        query = request.query_params.get("q", "").strip()
        layer = request.query_params.get("layer", "").strip()
        if layer not in catalog.LAYER_NAMES:
            layer = ""
        crumbs = [("Catalog", None)]
        try:
            datasets = read.list_datasets()
        except Exception as error:  # noqa: BLE001
            return page(request, "catalog.html", "catalog", crumbs, error=_service_error(error), query=query)
        run, run_error = None, ""
        try:
            run = home.latest_run_status(read)
        except Exception as error:  # noqa: BLE001 - the catalog still lists the tables, without their states
            run_error = _service_error(error)
        everything = catalog.entries(datasets, run)
        shown = catalog.filter_entries(everything, query, layer)
        return page(
            request, "catalog.html", "catalog", crumbs,
            query=query, layer=layer, layers=catalog.LAYERS, groups=catalog.by_layer(shown), total=len(everything),
            shown=len(shown), run=home.summarize_run(run) if run else None, run_error=run_error,
        )

    def find_asset(request: Request) -> Optional[catalog.Asset]:
        try:
            return catalog.resolve(read, request.path_params["table"])
        except catalog.UnknownTable:
            return None

    def asset_page(request: Request) -> Response:
        asset = find_asset(request)
        if asset is None:
            table = request.path_params["table"]
            return not_found_page(request, f"{table} is not a table in the data contract.")
        return page(
            request, "asset.html", "catalog", [("Catalog", "/catalog"), (asset.table, None)], asset=asset,
            layer_name=catalog.LAYER_NAMES.get(asset.layer, asset.layer),
        )

    def runs_page(request: Request) -> Response:
        job = request.query_params.get("job", "")
        if job not in dict(operations.JOBS):
            job = ""
        crumbs = [("Runs", None)]
        try:
            runs = read.list_runs(limit=operations.RUN_LIST_LIMIT, job=job)["runs"]
        except Exception as error:  # noqa: BLE001
            return page(request, "runs.html", "runs", crumbs, error=_service_error(error), job=job, jobs=operations.JOBS)
        return page(request, "runs.html", "runs", crumbs, rows=operations.run_rows(runs), job=job, jobs=operations.JOBS)

    def run_page(request: Request) -> Response:
        run_id = request.path_params["run_id"]
        if not operations.is_run_id(run_id):
            return not_found_page(request, f"{run_id} is not a run id.")
        crumbs = [("Runs", "/runs"), (run_id[:8], None)]
        try:
            status = read.get_run_status(run_id)
        except Exception as error:  # noqa: BLE001 - an unknown run is Dagster's answer, shown as it says
            return page(request, "run.html", "runs", crumbs, error=_service_error(error), run_id=run_id)
        return page(request, "run.html", "runs", crumbs, run=operations.summarize(status))

    def branches_page(request: Request) -> Response:
        crumbs = [("Branches", None)]
        try:
            branches = read.list_branches()
        except Exception as error:  # noqa: BLE001
            return page(request, "branches.html", "branches", crumbs, error=_service_error(error))
        runs, runs_error = [], ""
        try:
            runs = read.list_runs(limit=50)["runs"]
        except Exception as error:  # noqa: BLE001 - the branches still show, without their runs
            runs_error = _service_error(error)
        return page(
            request, "branches.html", "branches", crumbs,
            rows=operations.branch_rows(branches, runs), runs_error=runs_error,
        )

    def ingestion_page(request: Request) -> Response:
        ref = request.query_params.get("ref", "main") or "main"
        crumbs = [("Ingestion", None)]
        try:
            names = sorted((branch["name"] for branch in read.list_branches()["branches"]), key=lambda n: (n != "main", n))
        except Exception:  # noqa: BLE001 - without Nessie, only main can be asked for
            names = ["main"]
        if ref not in names:
            return not_found_page(request, f"{ref} is not a Nessie branch.")
        try:
            feed = operations.summarize_feed(read.get_ingestion_status(ref))
        except Exception as error:  # noqa: BLE001
            return page(request, "ingestion.html", "ingestion", crumbs, error=_service_error(error), ref=ref, refs=names)
        return page(request, "ingestion.html", "ingestion", crumbs, feed=feed, ref=ref, refs=names)

    # --- Panels (htmx) -------------------------------------------------------------------------

    def services_panel(request: Request) -> Response:
        try:
            statuses = check_services()
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "Service health", error)
        return panel(request, "panels/services.html", statuses=statuses)

    def run_panel(request: Request) -> Response:
        try:
            status = home.latest_run_status(read)
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "Dagster", error)
        try:
            sources = home.summarize_sources(read.get_ingestion_status())
        except Exception as error:  # noqa: BLE001 - the run still shows without the feed
            sources = home.Sources("UNREACHABLE", None, _service_error(error))
        summary = home.summarize_run(status) if status else None
        return panel(request, "panels/run.html", run=summary, sources=sources)

    def asset_panel(template: str, source: str, build: Callable[[catalog.Asset], Dict[str, Any]]) -> Callable:
        """A panel of a data asset page: the table must be in the contract; a failing service fails only it."""

        def endpoint(request: Request) -> Response:
            asset = find_asset(request)
            if asset is None:
                return PlainTextResponse("Not a table in the data contract", status_code=404)
            try:
                context = build(asset)
            except Exception as error:  # noqa: BLE001
                return panel_error(request, source, error)
            return panel(request, template, asset=asset, **context)

        return endpoint

    def known_tables() -> set:
        return set(catalog.table_index(read.list_datasets()))

    checks_panel = asset_panel(
        "panels/asset_checks.html", "Dagster", lambda asset: {"checks": catalog.latest_checks(read, asset)}
    )
    main_panel = asset_panel(
        "panels/asset_main.html", "DuckDB on main", lambda asset: {"main": catalog.on_main(read, asset)}
    )
    lineage_panel = asset_panel(
        "panels/asset_lineage.html", "Marquez",
        lambda asset: {"neighbors": catalog.lineage(read, asset, known_tables())},
    )
    rejections_panel = asset_panel(
        "panels/asset_rejections.html", "DuckDB on main",
        lambda asset: {"rejections": catalog.rejections(read, asset)},
    )

    def healthz(request: Request) -> Response:
        return PlainTextResponse("ok")

    async def not_found(request: Request, exc: Exception) -> Response:
        return not_found_page(request)

    return Starlette(
        routes=[
            Route("/", home_page),
            Route("/search", search_page),
            Route("/catalog", catalog_page),
            Route("/datasets/{table}", asset_page),
            Route("/runs", runs_page),
            Route("/runs/{run_id}", run_page),
            Route("/branches", branches_page),
            Route("/ingestion", ingestion_page),
            Route("/panels/services", services_panel),
            Route("/panels/run", run_panel),
            Route("/panels/datasets/{table}/checks", checks_panel),
            Route("/panels/datasets/{table}/main", main_panel),
            Route("/panels/datasets/{table}/lineage", lineage_panel),
            Route("/panels/datasets/{table}/rejections", rejections_panel),
            Route("/healthz", healthz),
            Mount("/static", StaticFiles(directory=str(PACKAGE_DIR / "static")), name="static"),
        ],
        exception_handlers={404: not_found},
    )


def search(read: Any, query: str) -> Dict[str, Any]:
    """Datasets (contract) and governed measures whose name or description contains the query."""
    needle = query.lower()

    def matches(*texts: Optional[str]) -> bool:
        return any(needle in (text or "").lower() for text in texts)

    datasets = [
        {
            **dataset,
            "table_links": [
                {
                    "table": table,
                    "page": f"/datasets/{table}",
                    "dagster": links.dagster_asset(table),
                    "lineage": links.marquez_dataset(table),
                    "catalog": links.nessie_table(table),
                }
                for table in dataset["tables"]
            ],
        }
        for dataset in read.list_datasets()["datasets"]
        if matches(dataset["name"], dataset.get("description"), *dataset["tables"])
    ]
    measures = [
        measure
        for measure in read.list_metrics()["measures"]
        if matches(measure["name"], measure.get("description"))
    ]
    return {"datasets": datasets[:SEARCH_RESULT_LIMIT], "measures": measures[:SEARCH_RESULT_LIMIT]}
