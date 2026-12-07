"""The NovaLake console's web application (Module 11, ADR-023): Starlette, Jinja2 templates, and htmx.

Pages are server-rendered. Each page is a shell whose panels load on their own (``hx-get`` on load), so a slow or
stopped service delays or fails only its own panel, and the panel says which service and why. Endpoints are plain
functions (Starlette runs them in its thread pool) because the read tools are synchronous.
"""

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from core.config import GATEWAY_DOMAIN
from platform_console import health, home, links
from platform_console.read_tier import ReadTier

PACKAGE_DIR = Path(__file__).resolve().parent
SEARCH_RESULT_LIMIT = 25

# The sidebar's sections. Each phase of Module 11 adds its pages here.
SECTIONS = (("home", "Home", "/"),)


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

    def page(request: Request, template: str, section: str, crumbs: List[str], **context: Any) -> Response:
        return templates.TemplateResponse(
            request, template, {"section": section, "crumbs": crumbs, **context}
        )

    def panel(request: Request, template: str, **context: Any) -> Response:
        return templates.TemplateResponse(request, template, context)

    def panel_error(request: Request, source: str, error: Exception) -> Response:
        return panel(request, "panels/error.html", source=source, message=_service_error(error))

    # --- Pages ---------------------------------------------------------------------------------

    def home_page(request: Request) -> Response:
        return page(request, "home.html", "home", ["Home"])

    def search_page(request: Request) -> Response:
        query = request.query_params.get("q", "").strip()
        results: Dict[str, Any] = {"datasets": [], "measures": []}
        error = ""
        if query:
            try:
                results = search(read, query)
            except Exception as exc:  # noqa: BLE001 - the page says what failed
                error = _service_error(exc)
        return page(request, "search.html", "", ["Search"], query=query, results=results, error=error)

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

    def healthz(request: Request) -> Response:
        return PlainTextResponse("ok")

    async def not_found(request: Request, exc: Exception) -> Response:
        return templates.TemplateResponse(
            request, "not_found.html", {"section": "", "crumbs": ["Not found"], "path": request.url.path},
            status_code=404,
        )

    return Starlette(
        routes=[
            Route("/", home_page),
            Route("/search", search_page),
            Route("/panels/services", services_panel),
            Route("/panels/run", run_panel),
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
