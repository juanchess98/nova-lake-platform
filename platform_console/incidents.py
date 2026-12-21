"""The incidents page (Module 12, feature 1): ``list_incidents`` of the chosen environment, open ones first.

Each incident shows its cause in one sentence, the evidence, what it blocks, and links: the run, where the failing
check is defined (``/source``), and the guide of the tool involved (the wiki). A cause the rules do not know says so
and shows the evidence; it never names a guess.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from platform_console.home import ago
from platform_console.wiki import page_href

# The guide that explains each cause's tool; causes of the source data point at the contract's guide.
GUIDES = {
    "cdc_connector_down": ("docs/tools/kafka-debezium.md", "Kafka and Debezium"),
    "wal_retained": ("docs/tools/postgres.md", "PostgreSQL"),
    "missing_source_file": ("docs/tools/dagster.md", "Dagster"),
    "unknown": ("docs/tools/dagster.md", "Dagster"),
}
CONTRACT_GUIDE = ("docs/tools/mcp.md", "MCP read tools")


@dataclass
class Incident:
    id: str
    open: bool
    cause: str
    known: bool
    summary: str
    action: str
    dataset: str
    evidence: List[str]
    started: str
    lasted: str
    runs: List[str]
    downstream: List[str]
    guide: Tuple[str, str]
    sources: List[Tuple[str, str]] = field(default_factory=list)

    @property
    def state(self) -> str:
        return "failed" if self.open else "ok"


def _duration(seconds: Optional[float]) -> str:
    return ago(seconds) if seconds is not None else ""


def incident_rows(found: Dict[str, Any], now: float) -> List[Incident]:
    rows = []
    for item in [*found.get("open", []), *found.get("closed", [])]:
        path, title = GUIDES.get(item["cause"], CONTRACT_GUIDE)
        sources = []
        for check in item.get("checks", [])[:3]:
            asset, name = check.split(":", 1)
            target = f"{asset.replace('/', '.')}#{name}"
            sources.append((f"/source?target={target}", target))
        started = item.get("started_at")
        rows.append(Incident(
            id=item["id"],
            open=item["open"],
            cause=item["cause"],
            known=item["known"],
            summary=item["summary"],
            action=item["recommended_action"],
            dataset=item["dataset"],
            evidence=item.get("evidence", []),
            started=ago(now - started) if started else "",
            lasted=_duration(item.get("duration_seconds")),
            runs=item.get("runs", []),
            downstream=item.get("downstream", []),
            guide=(page_href(path), title),
            sources=sources,
        ))
    return rows
