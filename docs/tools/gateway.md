# Gateway

## What it is in NovaLake

The gateway (Caddy) gives every web interface a name under `novalake.localhost` instead of a port: the console at the root, then `dagster.`, `lineage.`, `bi.`, `storage.`, `catalog.`, `spark.`, and `lab.`. It listens only on the host's loopback. Its routes are in `infra/gateway/Caddyfile` and must match `GATEWAY_ROUTES` in `core/config.py`. Since Module 11 ([ADR-023](../decisions.md#adr-023-a-platform-gateway-and-the-novalake-console)).

## How to reach it

- http://novalake.localhost and each tool by name, such as http://dagster.novalake.localhost.
- Container `novalake-gateway`, on `127.0.0.1:80` or `NOVALAKE_GATEWAY_PORT` from `.env`.
- Health of every service and route: `.\scripts\platform_health.ps1`.

## Common tasks

- Check every route answers: `.\scripts\platform_health.ps1`.
- Move the gateway off port 80: set `NOVALAKE_GATEWAY_PORT` in `.env`; the console's links then add the port.

## Good practices

- A new web interface gets a route in `infra/gateway/Caddyfile` and in `GATEWAY_ROUTES` together; deep links into it live only in `platform_console/links.py` ([ADR-023](../decisions.md#adr-023-a-platform-gateway-and-the-novalake-console); checked by `tests/test_platform_console.py`).
- Keep the gateway on the loopback: there is no authentication, so the platform is local and single-user ([ADR-023](../decisions.md#adr-023-a-platform-gateway-and-the-novalake-console)).

## Known problems

- **Scripts cannot resolve `*.novalake.localhost`.** Browsers and curl resolve any `*.localhost` name to the loopback; some runtimes (Python on Windows) do not. Use `http://127.0.0.1` with a `Host` header, or the service's own port.
- **A tool's page is blank behind the gateway.** The tool may need its own login (Superset, MinIO), or the service is down: the console's home page shows which.

## References

- [Module 11 - Platform Gateway and Console](../architecture/module_11_platform_console.md).
- [ADR-023](../decisions.md#adr-023-a-platform-gateway-and-the-novalake-console).
- Caddy documentation: https://caddyserver.com/docs/
