"""The NovaLake console's web application (Module 11, ADR-023): Starlette, Jinja2 templates, and htmx.

Pages are server-rendered. Each page is a shell whose panels load on their own (``hx-get`` on load), so a slow or
stopped service delays or fails only its own panel, and the panel says which service and why. Endpoints are plain
functions (Starlette runs them in its thread pool) because the read tools are synchronous.
"""

import base64
import binascii
import functools
import hashlib
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from core import actions
from core.config import DEFAULT_BRANCH, GATEWAY_DOMAIN
from core.environments import Environment, load_environments
from core.environments import resolve as resolve_environment
from platform_console import (
    catalog,
    charts,
    compare,
    develop,
    environment,
    features,
    governance,
    health,
    home,
    incidents,
    links,
    metrics,
    operate,
    operations,
    sql,
    wiki,
)
from platform_console.read_tier import ReadTier

PACKAGE_DIR = Path(__file__).resolve().parent
SEARCH_RESULT_LIMIT = 25
PALETTE_LIMIT = 8
RECENT_RUNS = 14  # pipeline runs the home page charts
POLL_SECONDS = 5  # how often a page that shows a running run asks for its new state
Crumb = Tuple[str, Optional[str]]

# The sidebar's sections. Each phase of Module 11 adds its pages here.
SECTIONS = (
    ("home", "Home", "/"),
    ("catalog", "Catalog", "/catalog"),
    ("runs", "Runs", "/runs"),
    ("incidents", "Incidents", "/incidents"),
    ("features", "Features", "/features"),
    ("branches", "Branches", "/branches"),
    ("compare", "Compare", "/compare"),
    ("ingestion", "Ingestion", "/ingestion"),
    ("sql", "SQL", "/sql"),
    ("metrics", "Metrics", "/metrics"),
    ("governance", "Governance", "/governance"),
    ("wiki", "Wiki", "/wiki"),
)

# How the sidebar groups the sections: by what a person comes to do. Every section is in exactly one group.
SECTION_GROUPS = (
    ("", ("home",)),
    ("Data", ("catalog", "metrics", "sql")),
    ("Operations", ("runs", "incidents", "ingestion")),
    ("Changes", ("features", "branches", "compare")),
    ("Reference", ("governance", "wiki")),
)


def grouped_sections() -> List[Tuple[str, List[Tuple[str, str, str]]]]:
    by_key = {section[0]: section for section in SECTIONS}
    return [(title, [by_key[key] for key in keys]) for title, keys in SECTION_GROUPS]


@functools.lru_cache(maxsize=64)
def _file_version(path: Path, modified: float) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def static_url(name: str) -> str:
    """A static file's address with its content's version (``/static/css/novalake.css?v=<hash>``): a browser that
    kept an older copy fetches the new one as soon as the file changes."""
    path = PACKAGE_DIR / "static" / name
    try:
        return f"/static/{name}?v={_file_version(path, path.stat().st_mtime)}"
    except OSError:
        return f"/static/{name}"


def _lower_first(text: str) -> str:
    """A sentence's start inside another sentence: "The data owner" -> "the data owner" (keeps "CI", "ADR")."""
    return text[:1].lower() + text[1:] if text else text


def _service_error(error: Exception) -> str:
    message = str(error) or type(error).__name__
    return message if len(message) <= 300 else message[:300] + "…"


def same_origin(request: Request) -> bool:
    """Whether a form was posted from this console: an action is never requested by another site's page."""
    origin = request.headers.get("origin")
    if origin:
        return urlparse(origin).netloc == request.headers.get("host", "")
    return request.headers.get("sec-fetch-site") == "same-origin"


def create_app(
    read: Optional[Any] = None,
    check_services: Optional[Callable[[], List[health.Status]]] = None,
    operator: Optional[Any] = None,
) -> Starlette:
    """The console. Tests pass a fake read tier, fake health checks, and a fake operate tier; the service uses the
    real ones."""
    read = read or ReadTier()
    operator = operator or operate.OperateTier()
    check_services = check_services or health.check_services
    templates = Jinja2Templates(directory=str(PACKAGE_DIR / "templates"))
    templates.env.globals.update(links=links, tools=links.TOOLS, section_groups=grouped_sections(), domain=GATEWAY_DOMAIN,
                                 poll_seconds=POLL_SECONDS, static=static_url)
    templates.env.filters["lower_first"] = _lower_first

    def branch_names() -> List[str]:
        """Nessie's branches, main first. Without Nessie, only main can be asked for."""
        try:
            names = [branch["name"] for branch in read.list_branches()["branches"]]
        except Exception:  # noqa: BLE001
            names = []
        return sorted(set(names) | {DEFAULT_BRANCH}, key=lambda name: (name != DEFAULT_BRANCH, name))

    def current_environment(request: Request, names: Optional[List[str]] = None) -> Environment:
        """The environment the person chose (ADR-024): ``?env=``, else the cookie, else production."""
        return environment.choose(request.query_params, request.cookies, (lambda: names) if names else branch_names)

    def remember(request: Request, response: Response, chosen: Environment) -> Response:
        """A page opened with ``?env=`` keeps that environment for its panels and the next pages."""
        if environment.requested(request.query_params) == chosen.name:
            response.set_cookie(
                environment.COOKIE, chosen.name, max_age=environment.COOKIE_MAX_AGE, httponly=True, samesite="lax"
            )
        return response

    def page(
        request: Request, template: str, section: str, crumbs: List[Crumb], status_code: int = 200, **context: Any
    ) -> Response:
        """A full page. ``crumbs`` are (label, href) pairs after NovaLake; the last one is the page itself. Every
        page shows the environment it reads and the selector to change it."""
        names = branch_names()
        env = context.pop("env", None) or current_environment(request, names)
        here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        response = templates.TemplateResponse(
            request,
            template,
            {
                "section": section, "crumbs": crumbs, "env": env, "env_options": environment.options(env, names),
                "here": here, **context,
            },
            status_code=status_code,
        )
        return remember(request, response, env)

    def panel(request: Request, template: str, **context: Any) -> Response:
        context.setdefault("env", current_environment(request))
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

    def choose_environment(request: Request) -> Response:
        """The selector's form: remember the environment, then go back to the page it was chosen on. It changes
        what the console shows, nothing on the platform."""
        chosen = environment.choose({environment.PARAMETER: request.query_params.get("env", "")}, {}, branch_names)
        response = RedirectResponse(environment.safe_next(request.query_params.get("next", "/")), status_code=303)
        response.set_cookie(
            environment.COOKIE, chosen.name, max_age=environment.COOKIE_MAX_AGE, httponly=True, samesite="lax"
        )
        return response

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
        env = current_environment(request)
        try:
            datasets = read.list_datasets()
        except Exception as error:  # noqa: BLE001
            return page(request, "catalog.html", "catalog", crumbs, error=_service_error(error), query=query, env=env)
        run, run_error = None, ""
        try:
            run = home.latest_run_status(read, env.name)
        except Exception as error:  # noqa: BLE001 - the catalog still lists the tables, without their states
            run_error = _service_error(error)
        everything = catalog.entries(datasets, run)
        shown = catalog.filter_entries(everything, query, layer)
        return page(
            request, "catalog.html", "catalog", crumbs,
            query=query, layer=layer, layers=catalog.LAYERS, groups=catalog.by_layer(shown), total=len(everything),
            shown=len(shown), counts=Counter(entry.layer for entry in everything),
            run=home.summarize_run(run, branch=env.nessie_branch) if run else None, run_error=run_error,
            env=env,
        )

    def find_asset(request: Request) -> Optional[catalog.Asset]:
        try:
            return catalog.resolve(read, request.path_params["table"])
        except catalog.UnknownTable:
            return None

    def requested_ref(request: Request, env: Environment) -> Optional[str]:
        """The ``ref`` parameter when it names an existing branch (the environment's branch by default), else
        None."""
        ref = request.query_params.get("ref", "") or env.nessie_branch
        return ref if ref in (DEFAULT_BRANCH, env.nessie_branch) or ref in branch_names() else None

    def asset_page(request: Request) -> Response:
        asset = find_asset(request)
        if asset is None:
            table = request.path_params["table"]
            return not_found_page(request, f"{table} is not a table in the data contract.")
        env = current_environment(request)
        ref = requested_ref(request, env)
        if ref is None:
            return not_found_page(request, f"{request.query_params['ref']} is not a Nessie branch.")
        return page(
            request, "asset.html", "catalog", [("Catalog", "/catalog"), (asset.table, None)], asset=asset,
            layer_name=catalog.LAYER_NAMES.get(asset.layer, asset.layer), ref=ref, env=env,
        )

    def run_durations(runs: List[Dict[str, Any]], rows: List[operations.RunRow]) -> Optional[charts.Chart]:
        timed = [
            {**run, "mark": "failed" if row.state == "failed" else "", "outcome": row.status.lower().replace("_", " "),
             "label": f"{row.job_label} run {row.short_id}"}
            for run, row in zip(runs, rows)
        ]
        return charts.run_durations(timed, time.time())

    def runs_page(request: Request) -> Response:
        job = request.query_params.get("job", "")
        if job not in dict(operations.JOBS):
            job = ""
        crumbs = [("Runs", None)]
        env = current_environment(request)
        try:
            # Actions run on no environment's data: their list is the platform's.
            scope = "" if job == operations.OPS_JOB else env.name
            runs = read.list_runs(limit=operations.RUN_LIST_LIMIT, job=job, env=scope)["runs"]
        except Exception as error:  # noqa: BLE001
            return page(
                request, "runs.html", "runs", crumbs, error=_service_error(error), job=job, jobs=operations.JOBS, env=env
            )
        rows = operations.run_rows(runs)
        return page(
            request, "runs.html", "runs", crumbs, rows=rows, job=job, jobs=operations.JOBS, env=env,
            durations=run_durations(runs, rows),
            running=any(row.state == "running" for row in rows),
        )

    def compare_page(request: Request) -> Response:
        """Two sides' data (Module 12): ``compare_data`` on every Gold and model table, then one table in detail."""
        env = current_environment(request)
        default_other = env.name if env.name != "main" else "dev"
        wanted = compare.parse(dict(request.query_params), default_other)
        crumbs = [("Compare", None)]
        context: Dict[str, Any] = {"request_": wanted, "sides": branch_names(), "tables": [], "env": env}
        if not wanted.error and request.query_params:
            try:
                found = read.compare_data(base=wanted.base, other=wanted.other)
                context.update(found=found, rows=compare.rows(found), tables=[t["table"] for t in found["tables"]])
                if wanted.table:
                    context["detail"] = read.compare_data(table=wanted.table, base=wanted.base, other=wanted.other)["tables"][0]
            except Exception as error:  # noqa: BLE001 - an unknown side or table, or a service down
                context["error"] = _service_error(error)
        return page(request, "compare.html", "compare", crumbs, **context)

    def incidents_page(request: Request) -> Response:
        """The chosen environment's incidents (Module 12): ``list_incidents``, open ones first."""
        env = current_environment(request)
        crumbs = [("Incidents", None)]
        try:
            found = read.list_incidents(env=env.name)
        except Exception as error:  # noqa: BLE001
            return page(request, "incidents.html", "incidents", crumbs, error=_service_error(error), env=env)
        return page(request, "incidents.html", "incidents", crumbs, env=env,
                    rows=incidents.incident_rows(found, time.time()), runs_read=found.get("runs_read", 0))

    def run_page(request: Request) -> Response:
        run_id = request.path_params["run_id"]
        if not operations.is_run_id(run_id):
            return not_found_page(request, f"{run_id} is not a run id.")
        crumbs = [("Runs", "/runs"), (run_id[:8], None)]
        try:
            status = read.get_run_status(run_id)
        except Exception as error:  # noqa: BLE001 - an unknown run is Dagster's answer, shown as it says
            return page(request, "run.html", "runs", crumbs, error=_service_error(error), run_id=run_id)
        if status.get("job") == operations.OPS_JOB:
            return page(request, "action_result.html", "runs", crumbs, result=operate.action_result(status))
        summary = operations.summarize(status)
        timeline = charts.run_timeline(status.get("step_timings") or {}, summary.steps, time.time())
        return page(request, "run.html", "runs", crumbs, run=summary, timeline=timeline)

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

    def features_page(request: Request) -> Response:
        crumbs = [("Features", None)]
        definition = load_environments()
        context = {"prefix": definition.feature_prefix, "created_from": definition.features_created_from}
        try:
            listing = read.list_environments()
        except Exception as error:  # noqa: BLE001
            return page(request, "features.html", "features", crumbs, error=_service_error(error), **context)
        return page(
            request, "features.html", "features", crumbs, groups=features.rows(listing, read.get_run_status),
            unavailable=operator.unavailable_reason(), **context,
        )

    # --- Actions (ADR-024): confirmed by the person, carried out by a novalake_ops run --------------------

    def action_page(request: Request) -> Response:
        """The confirmation page: exactly what the action will change, and the button that requests it. A request
        that is missing a parameter shows the form for it."""
        action_id = request.path_params["action"]
        if action_id not in actions.ACTIONS:
            return not_found_page(request, f"{action_id} is not a console action.")
        action = actions.ACTIONS[action_id]
        crumbs = [("Actions", None), (action.title, None)]
        params = {name: request.query_params.get(name, "") for name in action.params}
        try:
            confirm = operate.confirmation(action_id, params)
        except ValueError as error:
            return page(request, "action.html", "", crumbs, action=action, params=params,
                        error=str(error) if any(params.values()) or not action.params else "")
        data_change = None
        if action_id == "open_promotion":
            # Module 12: what the promotion does to the data, before the button. It informs, never blocks.
            try:
                target = actions.promotion_target(resolve_environment(params["source"]))
                found = read.compare_data(base=target.name, other=params["source"])
                data_change = {"summary": compare.summary(found), "feed_same": found["feed"]["same"],
                               "href": f"/compare?base={quote(target.name)}&other={quote(params['source'])}"}
            except Exception as error:  # noqa: BLE001
                data_change = {"summary": f"The data could not be compared: {_service_error(error)}", "feed_same": True,
                               "href": ""}
        return page(request, "action.html", "", crumbs, action=action, params=params, confirm=confirm,
                    unavailable=operator.unavailable_reason(), data_change=data_change)

    async def request_action(request: Request) -> Response:
        """The confirmation's button: request the action as a novalake_ops run, then show its result page."""
        action_id = request.path_params["action"]
        if action_id not in actions.ACTIONS:
            return not_found_page(request, f"{action_id} is not a console action.")
        if not same_origin(request):
            return PlainTextResponse("Actions are requested from the console's own pages only.", status_code=403)
        form = await request.form()
        action = actions.ACTIONS[action_id]
        params = {name: str(form.get(name, "")) for name in action.params}
        crumbs = [("Actions", None), (action.title, None)]

        def launch() -> str:
            return operator.request(action_id, params)

        try:
            run_id = await run_in_threadpool(launch)
        except ValueError as error:
            return page(request, "action.html", "", crumbs, action=action, params=params, error=str(error),
                        status_code=400)
        except Exception as error:  # noqa: BLE001 - Dagster or the ops location: the page says which
            return page(request, "action.html", "", crumbs, action=action, params=params,
                        confirm=operate.confirmation(action_id, params), failure=_service_error(error), status_code=503)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    def action_panel(request: Request) -> Response:
        """An action's result, refreshed by htmx until its run ends."""
        run_id = request.path_params["run_id"]
        if not operations.is_run_id(run_id):
            return PlainTextResponse("Not a run id", status_code=404)
        try:
            status = read.get_run_status(run_id)
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "Dagster", error)
        return panel(request, "panels/action_result.html", result=operate.action_result(status))

    def ingestion_page(request: Request) -> Response:
        env = current_environment(request)
        ref = request.query_params.get("ref", "") or env.nessie_branch
        crumbs = [("Ingestion", None)]
        names = branch_names()
        if ref not in names and ref != env.nessie_branch:  # the environment's own branch is always asked for
            return not_found_page(request, f"{ref} is not a Nessie branch.")
        try:
            feed = operations.summarize_feed(read.get_ingestion_status(ref))
        except Exception as error:  # noqa: BLE001
            return page(
                request, "ingestion.html", "ingestion", crumbs, error=_service_error(error), ref=ref, refs=names, env=env
            )
        return page(request, "ingestion.html", "ingestion", crumbs, feed=feed, ref=ref, refs=names, env=env)

    def load_measures() -> Tuple[Dict[str, Any], List[metrics.Measure], str]:
        """The listing, the measures with their dashboards and Gold columns, and why the dashboards are missing."""
        listing = read.list_metrics()
        uses: Dict[str, List[metrics.DashboardUse]] = {}
        bundle_error = ""
        try:
            uses = metrics.dashboard_uses()
        except Exception as error:  # noqa: BLE001 - the measures still show, without their dashboards
            bundle_error = _service_error(error)
        return listing, metrics.measures(listing, uses, metrics.reconciled_columns()), bundle_error

    def metrics_page(request: Request) -> Response:
        crumbs = [("Metrics", None)]
        try:
            _, measures, bundle_error = load_measures()
        except Exception as error:  # noqa: BLE001
            return page(request, "metrics.html", "metrics", crumbs, error=_service_error(error))
        return page(
            request, "metrics.html", "metrics", crumbs, groups=metrics.by_cube(measures), bundle_error=bundle_error
        )

    def metric_page(request: Request) -> Response:
        name = request.path_params["measure"]
        try:
            listing, measures, bundle_error = load_measures()
        except Exception as error:  # noqa: BLE001
            return page(request, "metrics.html", "metrics", [("Metrics", "/metrics"), (name, None)], error=_service_error(error))
        try:
            measure = metrics.find(measures, name)
        except metrics.UnknownMeasure:
            return not_found_page(request, f"{name} is not a governed measure.")
        try:
            form = metrics.parse_form(request.query_params, listing, measure)
        except metrics.BadQuery:
            form = metrics.QueryForm()
        dimensions, times = metrics.members_for(listing, measure.cube)
        return page(
            request, "metric.html", "metrics", [("Metrics", "/metrics"), (measure.name, None)],
            measure=measure, form=form, dimensions=dimensions, times=times, bundle_error=bundle_error,
            granularities=listing.get("time_granularities", []), row_limit=metrics.QUERY_ROW_LIMIT,
        )

    def governance_page(request: Request) -> Response:
        target = governance.clean_target(request.query_params.get("target", ""))
        policy, lookup_error = None, False
        if target:
            try:
                policy = governance.summarize(target, read.get_change_policy(target))
            except ValueError:
                lookup_error = True
        return page(
            request, "governance.html", "governance", [("Governance", None)],
            target=target, policy=policy, lookup_error=lookup_error, framework=governance.index(),
            examples=governance.EXAMPLES, max_length=governance.TARGET_MAX_LENGTH,
            status_code=404 if lookup_error else 200,
        )

    def locate(request: Request) -> Tuple[Dict[str, Any], int]:
        """The context of the source panel and page: the files of ``?target=`` in the chosen environment."""
        target = request.query_params.get("target", "").strip()[:200]
        env = current_environment(request)
        try:
            return {"target": target, "source": develop.development(read.locate_source(target, env=env.name))}, 200
        except ValueError as error:  # an unknown target, or a feature without a worktree here
            return {"target": target, "bad_target": str(error)}, 404

    def sql_page(request: Request) -> Response:
        """One read-only SELECT on the chosen environment's branch, through the ``query`` read tool."""
        env = current_environment(request)
        context: Dict[str, Any] = {
            "examples": sql.EXAMPLES, "max_length": sql.MAX_LENGTH, "row_limit": sql.ROW_LIMIT,
            "answer": sql.Answer(sql=sql.clean(request.query_params.get("q", ""))),
        }
        try:
            context["answer"] = sql.run(read, request.query_params.get("q", ""), env.nessie_branch)
        except Exception as error:  # noqa: BLE001
            context["error"] = _service_error(error)
        return page(request, "sql.html", "sql", [("SQL", None)], env=env, **context)

    def source_page(request: Request) -> Response:
        try:
            context, status = locate(request)
        except Exception as error:  # noqa: BLE001
            context, status = {"target": request.query_params.get("target", ""), "error": _service_error(error)}, 200
        return page(request, "source.html", "", [("Change", None)], status_code=status, **context)

    def wiki_page(request: Request) -> Response:
        """A documentation page of the chosen environment (Module 11 phase 7), or the wiki's search with ``?q=``."""
        env = current_environment(request)
        wiki_path = request.path_params.get("path", "")
        if wiki_path.endswith(wiki.PAGE_SUFFIX):
            return RedirectResponse(wiki.page_href(wiki.doc_path(wiki_path)), status_code=301)
        query = request.query_params.get("q", "").strip()[:200]
        try:
            listing = read.list_docs(env=env.name)
        except Exception as error:  # noqa: BLE001 - the page says which service failed
            return page(request, "wiki.html", "wiki", [("Wiki", None)], env=env, error=_service_error(error),
                        nodes=[], wiki_query=query)
        if query and not wiki_path:
            return wiki_search(request, env, listing, query)
        path = wiki.doc_path(wiki_path)
        nodes, trail = wiki.tree(listing["pages"], path)
        context: Dict[str, Any] = {"env": env, "nodes": nodes, "wiki_query": query, "listing": listing}
        try:
            answer = read.read_doc(path, env=env.name)
        except ValueError as error:
            folder_href = wiki.page_href(path)
            nodes, trail = wiki.tree(listing["pages"], folder_href)
            folder = wiki.find_folder(nodes, folder_href)
            if folder is None:
                return page(request, "wiki.html", "wiki", [("Wiki", "/wiki"), ("Not found", None)], status_code=404,
                            missing=str(error), **{**context, "nodes": nodes})
            crumbs = [("Wiki", "/wiki")] + [(node.title, node.href) for node in trail] + [(folder.title, None)]
            return page(request, "wiki.html", "wiki", crumbs, folder=folder, **{**context, "nodes": nodes})
        except Exception as error:  # noqa: BLE001
            return page(request, "wiki.html", "wiki", [("Wiki", None)], error=_service_error(error), **context)
        rendered = wiki.render(answer["text"], answer["path"], wiki.paths(listing["pages"]), links.repository_url(),
                               env.git_branch)
        root = develop.host_root(wiki.edit_tree(answer, env))
        origin = wiki.source(answer, answer["path"], env, root)
        if answer["path"] == wiki.HOME_PAGE:
            crumbs: List[Crumb] = [("Wiki", None)]
        else:
            crumbs = [("Wiki", "/wiki")] + [(node.title, node.href) for node in trail] + [(answer["title"], None)]
        return page(request, "wiki.html", "wiki", crumbs, doc=answer, rendered=rendered, origin=origin,
                    service_key=wiki.GUIDE_SERVICES.get(answer["path"]), **context)

    def wiki_search(request: Request, env: Environment, listing: Dict[str, Any], query: str) -> Response:
        nodes, _ = wiki.tree(listing["pages"], "")
        results: List[Dict[str, Any]] = []
        error = ""
        try:
            for result in read.search_docs(query, env=env.name, limit=wiki.SEARCH_LIMIT)["results"]:
                anchor = wiki.slug(result["heading"]) if result.get("heading") and result["heading"] != result["title"] else ""
                results.append({**result, "href": wiki.page_href(result["path"], anchor)})
        except ValueError as exc:
            error = str(exc)
        except Exception as exc:  # noqa: BLE001
            error = _service_error(exc)
        return page(request, "wiki.html", "wiki", [("Wiki", "/wiki"), ("Search", None)], env=env, nodes=nodes,
                    wiki_query=query, results=results, search_error=error, listing=listing)

    def wiki_file(request: Request) -> Response:
        """An image under docs/ for the wiki's pages, as the read tool serves it. Scripts in an SVG never run: the
        response is sandboxed when opened on its own, and pages show images with <img>."""
        env = current_environment(request)
        path = f"{wiki.DOCS_PREFIX}{request.path_params['path']}"
        if not wiki.is_image(path):
            return not_found_page(request, "The wiki serves only images.")
        try:
            answer = read.read_doc(path, env=env.name)
            content = base64.b64decode(answer["base64"], validate=True)
        except (ValueError, KeyError, binascii.Error) as error:
            return not_found_page(request, str(error))
        return Response(
            content,
            media_type=answer["media_type"],
            headers={
                "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=60",
            },
        )

    # --- Panels (htmx) -------------------------------------------------------------------------

    def palette_panel(request: Request) -> Response:
        """The command palette's results (Ctrl+K): pages, then tables and measures whose name matches."""
        query = request.query_params.get("q", "").strip()[:100]
        needle = query.lower()
        pages = [(name, href) for _key, name, href in SECTIONS if needle in name.lower()]
        pages += [(f"SQL: {query}", f"/sql?q={quote(query)}")] if needle.startswith("select") else []
        results: Dict[str, Any] = {"datasets": [], "measures": []}
        error = ""
        if query:
            try:
                results = search(read, query)
            except Exception as exc:  # noqa: BLE001 - pages still show
                error = _service_error(exc)
        tables = [link["table"] for dataset in results["datasets"] for link in dataset["table_links"]][:PALETTE_LIMIT]
        measures = [measure["name"] for measure in results["measures"]][:PALETTE_LIMIT]
        documents: List[Dict[str, str]] = []
        if query:
            try:
                found = read.search_docs(query, env=current_environment(request).name, limit=wiki.PALETTE_LIMIT)
                documents = [{"title": item["title"], "href": wiki.page_href(item["path"])} for item in found["results"]]
            except Exception:  # noqa: BLE001 - the wiki's own search page says why
                documents = []
        return panel(request, "panels/palette.html", query=query, pages=pages, tables=tables, measures=measures,
                     documents=documents, error=error)

    def source_panel(request: Request) -> Response:
        try:
            context, _ = locate(request)  # htmx swaps only 2xx answers: a bad target says so in the panel
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "The MCP read tools", error)
        return panel(request, "panels/source.html", **context)

    def recent_runs_panel(request: Request) -> Response:
        """The home page's newest pipeline runs of the environment: how long each took and which failed."""
        env = current_environment(request)
        try:
            runs = read.list_runs(limit=RECENT_RUNS, job=home.PIPELINE_JOB, env=env.name)["runs"]
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "Dagster", error)
        rows = operations.run_rows(runs)
        return panel(request, "panels/recent_runs.html", rows=rows, durations=run_durations(runs, rows), env=env)

    def services_panel(request: Request) -> Response:
        try:
            statuses = check_services()
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "Service health", error)
        return panel(request, "panels/services.html", statuses=statuses)

    def wiki_service_panel(request: Request) -> Response:
        """A tool guide's service: its health and its link through the gateway."""
        key = request.path_params["key"]
        try:
            service = next((status for status in check_services() if status.key == key), None)
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "Service health", error)
        return panel(request, "panels/wiki_service.html", service=service)

    def run_panel(request: Request) -> Response:
        env = current_environment(request)
        try:
            status = home.latest_run_status(read, env.name)
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "Dagster", error)
        try:
            sources = home.summarize_sources(read.get_ingestion_status(env.nessie_branch))
        except Exception as error:  # noqa: BLE001 - the run still shows without the feed
            sources = home.Sources("UNREACHABLE", None, _service_error(error))
        try:
            env_health = read.get_environment_health(env.name)
        except Exception:  # noqa: BLE001 - without it the page says when the data was published, not that it is current
            env_health = None
        summary = home.summarize_run(status, branch=env.nessie_branch, health=env_health) if status else None
        return panel(request, "panels/run.html", run=summary, sources=sources, env=env)

    def asset_panel(
        template: str, source: str, build: Callable[[catalog.Asset, str, Environment], Dict[str, Any]]
    ) -> Callable:
        """A panel of a data asset page: the table must be in the contract, and a ``ref`` an existing branch;
        a failing service fails only it."""

        def endpoint(request: Request) -> Response:
            asset = find_asset(request)
            if asset is None:
                return PlainTextResponse("Not a table in the data contract", status_code=404)
            env = current_environment(request)
            ref = requested_ref(request, env)
            if ref is None:
                return PlainTextResponse("Not a Nessie branch", status_code=404)
            try:
                context = build(asset, ref, env)
            except Exception as error:  # noqa: BLE001
                return panel_error(request, source.format(branch=env.nessie_branch), error)
            return panel(request, template, asset=asset, ref=ref, env=env, **context)

        return endpoint

    def known_tables() -> set:
        return set(catalog.table_index(read.list_datasets()))

    checks_panel = asset_panel(
        "panels/asset_checks.html", "Dagster",
        lambda asset, _ref, env: {"checks": catalog.latest_checks(read, asset, env.name)},
    )
    main_panel = asset_panel(
        "panels/asset_main.html", "DuckDB on {branch}",
        lambda asset, _ref, env: {"main": catalog.on_main(read, asset, ref=env.nessie_branch)},
    )
    def lineage_context(asset: catalog.Asset, env: Environment) -> Dict[str, Any]:
        neighbors = catalog.lineage(read, asset, known_tables(), env.name)
        upstream = neighbors.direct_upstream
        graph = charts.lineage_graph(
            asset.table, [name for name in upstream if not name.endswith(".csv")],
            [name for name in upstream if name.endswith(".csv")], neighbors.direct_downstream,
        )
        return {"neighbors": neighbors, "graph": graph}

    lineage_panel = asset_panel(
        "panels/asset_lineage.html", "Marquez", lambda asset, _ref, env: lineage_context(asset, env),
    )

    def history_context(asset: catalog.Asset, env: Environment) -> Dict[str, Any]:
        history = read.get_table_history(asset.table, env=env.name)
        return {
            "history": history,
            "row_chart": charts.row_counts(history),
            "gap_chart": charts.publish_gaps(history, time.time()),
        }

    history_panel = asset_panel(
        "panels/asset_history.html", "Dagster", lambda asset, _ref, env: history_context(asset, env),
    )
    rejections_panel = asset_panel(
        "panels/asset_rejections.html", "DuckDB",
        lambda asset, ref, _env: {"rejections": catalog.rejections(read, asset, ref)},
    )

    def metric_query_panel(request: Request) -> Response:
        """The value of a measure on main for the form's parameters; the page's URL follows the form."""
        name = request.path_params["measure"]
        try:
            listing = read.list_metrics()
            measure = metrics.find(metrics.measures(listing, {}, metrics.reconciled_columns()), name)
        except metrics.UnknownMeasure:
            return PlainTextResponse("Not a governed measure", status_code=404)
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "The semantic model", error)
        context: Dict[str, Any] = {"measure": measure, "row_limit": metrics.QUERY_ROW_LIMIT}
        try:
            form = metrics.parse_form(request.query_params, listing, measure)
        except metrics.BadQuery as error:
            return panel(request, "panels/metric_query.html", bad_query=str(error), **context)
        env = current_environment(request)
        arguments = metrics.tool_arguments(measure, form)
        if not env.is_production:
            arguments["env"] = env.name  # a preview on the environment's data, labelled as such
        try:
            answer = read.query_metric(**arguments)
        except ValueError as error:  # the tool refused the query: say why, as it does to agents
            return panel(request, "panels/metric_query.html", bad_query=str(error), **context)
        except Exception as error:  # noqa: BLE001
            return panel_error(request, "Cube", error)
        chart, chart_note = metrics.chart(answer, measure, form)
        response = panel(
            request, "panels/metric_query.html", form=form, call=metrics.tool_call(arguments),
            chart=chart, chart_note=chart_note,
            answer=metrics.summarize_answer(answer, measure, form, listing), preview=answer.get("preview"),
            env=env, **context,
        )
        if request.headers.get("HX-Trigger") == "metric-form":  # a submitted form, not the page's first load
            response.headers["HX-Push-Url"] = measure.url + form.query_string()
        return response

    def healthz(request: Request) -> Response:
        return PlainTextResponse("ok")

    async def not_found(request: Request, exc: Exception) -> Response:
        return not_found_page(request)

    return Starlette(
        routes=[
            Route("/", home_page),
            Route("/search", search_page),
            Route("/env", choose_environment),
            Route("/catalog", catalog_page),
            Route("/datasets/{table}", asset_page),
            Route("/runs", runs_page),
            Route("/runs/{run_id}", run_page),
            Route("/incidents", incidents_page),
            Route("/compare", compare_page),
            Route("/features", features_page),
            Route("/actions/{action}", action_page, methods=["GET"]),
            Route("/actions/{action}", request_action, methods=["POST"]),
            Route("/panels/actions/{run_id}", action_panel),
            Route("/branches", branches_page),
            Route("/ingestion", ingestion_page),
            Route("/metrics", metrics_page),
            Route("/metrics/{measure}", metric_page),
            Route("/governance", governance_page),
            Route("/source", source_page),
            Route("/sql", sql_page),
            Route("/wiki", wiki_page),
            Route("/wiki/{path:path}", wiki_page),
            Route("/wiki-files/{path:path}", wiki_file),
            Route("/panels/services", services_panel),
            Route("/panels/run", run_panel),
            Route("/panels/recent-runs", recent_runs_panel),
            Route("/panels/source", source_panel),
            Route("/panels/palette", palette_panel),
            Route("/panels/wiki/service/{key}", wiki_service_panel),
            Route("/panels/datasets/{table}/checks", checks_panel),
            Route("/panels/datasets/{table}/main", main_panel),
            Route("/panels/datasets/{table}/lineage", lineage_panel),
            Route("/panels/datasets/{table}/history", history_panel),
            Route("/panels/datasets/{table}/rejections", rejections_panel),
            Route("/panels/metrics/{measure}/query", metric_query_panel),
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
