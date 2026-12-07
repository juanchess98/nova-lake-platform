# Module 10 (ADR-022): Cube, the semantic layer, from the official image. It runs no platform Python code,
# so it is not a stage of infra/spark/Dockerfile.
#
# Module 11, phase 6 (ADR-024, spike addendum): Cube 1.8.x bundles @duckdb/node-api 1.5.6, which reads only the
# default branch of the Iceberg REST catalog. DuckDB 2.0 reads any ref from <catalog>/<ref>, so the image replaces
# the bundled package and its bindings with a pinned 2.0.x. Cube's own DuckDB driver runs unchanged on it.
#
# The DuckDB extensions the driver loads are installed at build time: at run time the driver's INSTALL finds them,
# so Cube starts without downloading anything. avro is listed because the iceberg extension otherwise
# auto-installs it later, after httpfs is loaded, and that download fails on the image's CA certificates.
FROM cubejs/cube:v1.8.37

ARG DUCKDB_NODE_API_VERSION=2.0.1-r.1

RUN mkdir -p /tmp/duckdb2 \
  && cd /tmp/duckdb2 \
  && npm init -y >/dev/null \
  && npm install --no-audit --no-fund --omit=dev "@duckdb/node-api@${DUCKDB_NODE_API_VERSION}" \
  && for package in node-api node-bindings node-bindings-linux-x64; do \
       rm -rf "/cube/node_modules/@duckdb/${package}" \
       && cp -r "/tmp/duckdb2/node_modules/@duckdb/${package}" "/cube/node_modules/@duckdb/${package}"; \
     done \
  && rm -rf /tmp/duckdb2 \
  && node -e "const v = require('@duckdb/node-api/package.json').version; \
       if (v !== process.env.DUCKDB_NODE_API_VERSION) { console.error('node-api ' + v); process.exit(1); }"

RUN node -e "const { DuckDBInstance } = require('@duckdb/node-api'); \
  (async () => { const connection = await (await DuckDBInstance.create(':memory:')).connect(); \
  for (const extension of ['avro', 'httpfs', 'iceberg']) { await connection.run('INSTALL ' + extension); } })() \
  .catch((error) => { console.error(error); process.exit(1); });"
