"""The NovaLake console (Module 11, ADR-023): a read-only web application for people.

It answers the questions that span the platform's services (is the platform healthy, what did the last run do,
where does a table come from) with the same read tools agents use through the MCP server, and links into the
tool that owns each detail (Dagster, Marquez, Superset, MinIO, Nessie, Spark) through the gateway's names.

- ``read_tier``: the only way the console reads platform data, limited to the MCP read tools;
- ``links``: deep links into each tool, built from ``core.config``'s gateway names;
- ``health``: service and gateway checks (also ``python -m platform_console.health``, used by
  ``scripts/platform_health``);
- ``home``: the home page's facts, as plain data;
- ``app``: the Starlette application and its pages.
"""
