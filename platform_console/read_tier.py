"""The console's only access to platform data: the MCP server's read tools (ADR-018, ADR-023).

Every page reads through a ``ReadTier``. It exposes the methods of ``platform_mcp.tools.PlatformTools`` that the
MCP server registers as read tools, and nothing else: not the clients behind them (``launch_run`` and the Nessie
branch operations live there), and no other module that writes. So the console and agents see the same facts,
and the console cannot change a table, a branch, a run, or a file. ``tests/test_platform_console.py`` checks that
``READ_TOOLS`` matches the server's tools and that the console imports no writer.
"""

import threading
from typing import Any, Callable, Optional

READ_TOOLS = frozenset(
    {
        "list_environments",
        "list_datasets",
        "describe_dataset",
        "list_runs",
        "get_run_status",
        "get_asset_checks",
        "get_table_history",
        "get_environment_health",
        "diagnose_run",
        "list_incidents",
        "compare_data",
        "list_branches",
        "get_lineage",
        "query",
        "locate_source",
        "run_quality_check",
        "get_rejections",
        "inspect_source_file",
        "get_ingestion_status",
        "get_change_policy",
        "list_metrics",
        "query_metric",
        "list_docs",
        "read_doc",
        "search_docs",
    }
)


def _platform_tools() -> Any:
    # Imported on first use: it loads the contract and the pipeline registry (and needs the platform image).
    from platform_mcp.tools import PlatformTools

    return PlatformTools()


class NotAReadTool(AttributeError):
    """The console asked for something outside the read tier."""


class ReadTier:
    """The MCP read tools, built once on first use and shared by every request."""

    def __init__(self, factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = factory or _platform_tools
        self._tools: Any = None
        self._lock = threading.Lock()

    def _instance(self) -> Any:
        with self._lock:
            if self._tools is None:
                self._tools = self._factory()
            return self._tools

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in READ_TOOLS:
            raise NotAReadTool(f"{name!r} is not a read tool: the console reads only through the MCP read tier")
        return getattr(self._instance(), name)
