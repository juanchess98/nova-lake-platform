// Cube configuration for NovaLake (Module 10, ADR-022). The data model is in model/cubes/*.yml.
//
// Cube reads the Iceberg tables of main through DuckDB, read-only: the same MinIO secret and catalog ATTACH as
// core/duck.py, from the same NOVALAKE_* settings. The ATTACH endpoint is the catalog root, not <root>/<ref>:
// DuckDB 1.5 appends the prefix Nessie's config returns (main|<warehouse>), so it reads the default branch, main,
// and cannot be pointed at a run branch. BI and agents see only published data, by construction.

const setting = (name, fallback) => process.env[name] || fallback;
const literal = (value) => `'${String(value).replace(/'/g, "''")}'`;

const s3 = new URL(setting("NOVALAKE_S3_ENDPOINT", "http://minio:9000"));
const catalogRoot = setting("NOVALAKE_CATALOG_URI", "http://nessie:19120/iceberg").replace(/\/+$/, "");

const initSql = [
  "CREATE OR REPLACE SECRET novalake_minio (TYPE s3, " +
    `KEY_ID ${literal(setting("NOVALAKE_S3_ACCESS_KEY", "novalake"))}, ` +
    `SECRET ${literal(setting("NOVALAKE_S3_SECRET_KEY", "novalake123"))}, ` +
    `ENDPOINT ${literal(s3.host)}, URL_STYLE 'path', USE_SSL ${s3.protocol === "https:"}, ` +
    `REGION ${literal(setting("NOVALAKE_S3_REGION", "us-east-1"))})`,
  `ATTACH 'novalake' AS novalake (TYPE iceberg, ENDPOINT ${literal(catalogRoot)}, ` +
    "AUTHORIZATION_TYPE 'none', ACCESS_DELEGATION_MODE 'none', READ_ONLY)",
].join(";\n");

module.exports = {
  driverFactory: () => ({ type: "duckdb", initSql }),
};
