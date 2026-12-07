"""Health of the platform's services and of the gateway's routes (Module 11, ADR-023).

The console's home page checks each service from inside the Compose network. ``scripts/platform_health`` runs
this module in the console container (``python -m platform_console.health``): it checks the services, then
every gateway route by name, and exits 1 when a required one fails.
"""

import argparse
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from core.config import (
    CUBE_URL,
    GATEWAY_INTERNAL_URL,
    GATEWAY_ROUTES,
    KAFKA_CONNECT_URL,
    NESSIE_API_URI,
    S3_ENDPOINT,
    SPARK_MASTER_UI_URL,
    SUPERSET_URL,
    gateway_host,
)
from platform_mcp.clients import DAGSTER_GRAPHQL_URL, MARQUEZ_URL

TIMEOUT_SECONDS = 3.0

# fetch(url, headers, timeout) -> HTTP status. Tests replace it; redirects are not followed (a redirect answers).
Fetch = Callable[[str, Dict[str, str], float], int]


@dataclass(frozen=True)
class Service:
    key: str
    name: str
    role: str
    health_url: str
    route: Optional[str] = None  # gateway route of its web interface, if it has one
    optional: bool = False  # down is expected (a Compose profile that is off)


SERVICES = (
    Service("dagster", "Dagster", "Orchestration", DAGSTER_GRAPHQL_URL.removesuffix("/graphql") + "/server_info", "dagster"),
    Service("marquez", "Marquez", "Lineage", MARQUEZ_URL + "/api/v1/namespaces", "lineage"),
    Service("nessie", "Nessie", "Catalog and branches", NESSIE_API_URI + "/config", "catalog"),
    Service("minio", "MinIO", "Table storage", S3_ENDPOINT.rstrip("/") + "/minio/health/live", "storage"),
    Service("spark", "Spark", "Compute", SPARK_MASTER_UI_URL + "/json/", "spark"),
    Service("kafka-connect", "Debezium", "Change data capture", KAFKA_CONNECT_URL + "/connectors"),
    Service("cube", "Cube", "Governed measures", CUBE_URL + "/readyz"),
    Service("superset", "Superset", "Dashboards", SUPERSET_URL + "/health", "bi"),
    Service("lab", "JupyterLab", "Notebooks", "http://notebook-lab:8888/api", "lab", optional=True),
)

# Routes whose upstream may be off (a Compose profile): the gateway answers 502 for them, which is not a failure.
OPTIONAL_ROUTES = frozenset({"lab"})


@dataclass(frozen=True)
class Status:
    key: str
    name: str
    role: str
    up: bool
    optional: bool
    latency_ms: int
    detail: str
    route: Optional[str] = None

    @property
    def state(self) -> str:
        if self.up:
            return "up"
        return "off" if self.optional else "down"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003 - urllib's signature
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def fetch(url: str, headers: Dict[str, str], timeout: float) -> int:
    request = urllib.request.Request(url, headers=headers)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:  # 3xx (not followed), 4xx, 5xx: the service answered
        return error.code


def _answered(status: int) -> bool:
    """A service is up when it answers below 500: a redirect to a login page or a 401 still means it runs."""
    return 0 < status < 500


def check_service(service: Service, fetch_status: Fetch = fetch, timeout: float = TIMEOUT_SECONDS) -> Status:
    start = time.perf_counter()
    try:
        code = fetch_status(service.health_url, {}, timeout)
        up, detail = _answered(code), f"HTTP {code}"
    except Exception as error:  # noqa: BLE001 - any failure to answer is "down", with its reason
        up, detail = False, f"{type(error).__name__}: {error}"[:200]
    latency = int((time.perf_counter() - start) * 1000)
    return Status(service.key, service.name, service.role, up, service.optional, latency, detail, service.route)


def check_services(
    services=SERVICES, fetch_status: Fetch = fetch, timeout: float = TIMEOUT_SECONDS
) -> List[Status]:
    """Every service, in parallel, in the order given."""
    with ThreadPoolExecutor(max_workers=len(services) or 1) as pool:
        return list(pool.map(lambda service: check_service(service, fetch_status, timeout), services))


def check_routes(fetch_status: Fetch = fetch, timeout: float = TIMEOUT_SECONDS) -> List[Status]:
    """Every gateway route by name: a request to the gateway with the route's Host header."""

    def check(route: str) -> Status:
        start = time.perf_counter()
        host = gateway_host(route)
        try:
            code = fetch_status(GATEWAY_INTERNAL_URL + "/", {"Host": host}, timeout)
            up, detail = _answered(code), f"HTTP {code}"
        except Exception as error:  # noqa: BLE001
            up, detail = False, f"{type(error).__name__}: {error}"[:200]
        latency = int((time.perf_counter() - start) * 1000)
        return Status(route, host, "gateway route", up, route in OPTIONAL_ROUTES, latency, detail, route)

    with ThreadPoolExecutor(max_workers=len(GATEWAY_ROUTES)) as pool:
        return list(pool.map(check, GATEWAY_ROUTES))


def report(statuses: List[Status]) -> bool:
    """Print one line per check; True when every required check passed."""
    ok = True
    for status in statuses:
        label = {"up": "OK", "off": "OFF", "down": "FAIL"}[status.state]
        print(f"{label}: {status.name} ({status.role}) {status.detail} in {status.latency_ms} ms", flush=True)
        ok = ok and status.state != "down"
    return ok


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Health of the NovaLake services and gateway routes.")
    parser.add_argument("--services-only", action="store_true", help="skip the gateway routes")
    args = parser.parse_args(argv)
    ok = report(check_services())
    if not args.services_only:
        ok = report(check_routes()) and ok
    print("OK: every required service and route answers" if ok else "FAIL: see the lines above", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
