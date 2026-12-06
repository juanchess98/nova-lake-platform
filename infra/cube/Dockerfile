# Module 10 (ADR-022): Cube, the semantic layer, from the official image. It runs no platform Python code,
# so it is not a stage of infra/spark/Dockerfile. The DuckDB extensions its driver loads are installed at build
# time: at run time the driver's INSTALL finds them, so Cube starts without downloading anything.
# avro is listed because the iceberg extension otherwise auto-installs it later, after httpfs is loaded, and that
# download fails on the image's CA certificates (ADR-022, spike addendum).
FROM cubejs/cube:v1.8.37

RUN node -e "const { DuckDBInstance } = require('@duckdb/node-api'); \
  (async () => { const connection = await (await DuckDBInstance.create(':memory:')).connect(); \
  for (const extension of ['avro', 'httpfs', 'iceberg']) { await connection.run('INSTALL ' + extension); } })() \
  .catch((error) => { console.error(error); process.exit(1); });"
