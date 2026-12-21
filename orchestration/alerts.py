"""Alerts on production's health (Module 12, ADR-025).

A Dagster sensor reads ``get_environment_health("main")``, the same answer the home page and agents read, and
reports the problems that need a person: a pipeline run that did not publish, data past the contract's limit, a
change feed that stopped (the connector or its task), WAL past its limit, and a backup too old. The sensor's cursor
keeps what is open, so each problem sends one message when it starts and one when it ends.

Messages go outside the platform only when ``NOVALAKE_ALERT_WEBHOOK_URL`` is set (Slack, Teams, Discord, or ntfy):
it is empty by default, so nothing leaves the machine unless a person decides it. A message names the environment
and the problem, and links to the console's incidents; never rows or business numbers. A webhook that fails is
logged and never fails the sensor.

Limit: when Docker is off nothing alerts. The first evaluation after a start reports what went stale meanwhile.
"""

import json
import os
import urllib.request
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from core.config import GATEWAY_DOMAIN

WEBHOOK_ENV_VAR = "NOVALAKE_ALERT_WEBHOOK_URL"
ALERT_ENVIRONMENT = "main"
SENSOR_NAME = "novalake_alerts"
SENSOR_INTERVAL_SECONDS = 300
WEBHOOK_TIMEOUT_SECONDS = 10
# The problems of get_environment_health that alert. The others show on the home page only.
ALERT_KINDS = ("run_failed", "stale", "never_published", "feed_stopped", "wal_lost", "backup_stale")

Sender = Callable[[str, str], None]


def incidents_url(environment: str = ALERT_ENVIRONMENT) -> str:
    return f"http://{GATEWAY_DOMAIN}/incidents?env={environment}"


def open_problems(health: Mapping[str, Any]) -> Dict[str, str]:
    """The alerting problems of a health answer, by kind: {kind: message}."""
    return {p["kind"]: p["message"] for p in health.get("problems", []) if p["kind"] in ALERT_KINDS}


def transitions(previous: Mapping[str, str], current: Mapping[str, str], environment: str = ALERT_ENVIRONMENT) -> List[str]:
    """The messages to send: one per problem that started, one per problem that ended. A problem still open
    sends nothing, even when its message changed (an age that grew)."""
    link = incidents_url(environment)
    started = [f"NovaLake {environment}: {current[kind]} {link}" for kind in current if kind not in previous]
    ended = [f"NovaLake {environment}: resolved. {previous[kind]}" for kind in previous if kind not in current]
    return started + ended


def post_webhook(url: str, text: str) -> None:
    """POST one message. ``text`` is read by Slack and Teams, ``content`` by Discord; ntfy shows the body."""
    body = json.dumps({"text": text, "content": text}).encode()
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=WEBHOOK_TIMEOUT_SECONDS):
        pass


def evaluate(
    cursor: Optional[str],
    health: Mapping[str, Any],
    webhook_url: str = "",
    send: Sender = post_webhook,
    log: Callable[[str], None] = print,
) -> Tuple[str, List[str]]:
    """One evaluation: the new cursor and the messages it produced. Messages are sent when a webhook is set."""
    previous: Dict[str, str] = json.loads(cursor) if cursor else {}
    current = open_problems(health)
    messages = transitions(previous, current, str(health.get("environment") or ALERT_ENVIRONMENT))
    for message in messages:
        log(message)
        if webhook_url:
            try:
                send(webhook_url, message)
            except Exception as error:  # noqa: BLE001 - the alert stays in the logs and on the home page
                log(f"The alert webhook failed: {type(error).__name__}: {str(error)[:200]}")
    return json.dumps(current, sort_keys=True), messages


def build_sensor() -> Any:
    from dagster import DefaultSensorStatus, SensorEvaluationContext, SkipReason, sensor

    @sensor(
        name=SENSOR_NAME,
        minimum_interval_seconds=SENSOR_INTERVAL_SECONDS,
        default_status=DefaultSensorStatus.RUNNING,
        description=(
            "Reads main's health (get_environment_health) and reports each problem once when it starts and once "
            f"when it ends: in the logs, and to {WEBHOOK_ENV_VAR} when it is set. Launches no run."
        ),
    )
    def _alerts(context: SensorEvaluationContext) -> Any:
        from platform_mcp.tools import PlatformTools

        health = PlatformTools().get_environment_health(ALERT_ENVIRONMENT)
        cursor, messages = evaluate(context.cursor, health, os.getenv(WEBHOOK_ENV_VAR, "").strip(), log=context.log.info)
        context.update_cursor(cursor)
        open_kinds = sorted(json.loads(cursor))
        return SkipReason(f"{len(messages)} alert(s) sent; open: {', '.join(open_kinds) or 'none'}.")

    return _alerts
