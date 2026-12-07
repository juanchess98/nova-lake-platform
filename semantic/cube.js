// Cube configuration for NovaLake (Module 10, ADR-022). The data model is in model/cubes/*.yml.
//
// Cube reads the Iceberg tables through DuckDB, read-only: the same MinIO secret and catalog ATTACH as
// core/duck.py, from the same NOVALAKE_* settings.
//
// Environments (ADR-024): the Nessie branch Cube reads is the "ref" of the request's security context (the
// claim core.semantic.api_token signs). Without one, Cube reads main: BI (Superset) and query_metric see only
// published production data. Each ref gets its own app and orchestrator id, so its own driver and cache. The ref becomes a path
// segment URL-encoded, like core.config.catalog_uri (feature/x -> feature%2Fx). The image's DuckDB 2.0 reads
// <catalog>/<ref>; DuckDB 1.5 could not (infra/cube/Dockerfile).

const setting = (name, fallback) => process.env[name] || fallback;
const literal = (value) => `'${String(value).replace(/'/g, "''")}'`;

const DEFAULT_REF = "main";
// Branch names of environments, features, and runs: letters, digits, dots, dashes, and one feature slash.
const REF_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,80}(\/[A-Za-z0-9][A-Za-z0-9._-]{0,80})?$/;

const s3 = new URL(setting("NOVALAKE_S3_ENDPOINT", "http://minio:9000"));
const catalogRoot = setting("NOVALAKE_CATALOG_URI", "http://nessie:19120/iceberg").replace(/\/+$/, "");

const refOf = (securityContext) => {
  const ref = (securityContext && securityContext.ref) || DEFAULT_REF;
  if (!REF_PATTERN.test(ref)) {
    throw new Error(`Invalid Nessie ref ${JSON.stringify(ref)}`);
  }
  return ref;
};

const initSql = (ref) =>
  [
    "CREATE OR REPLACE SECRET novalake_minio (TYPE s3, " +
      `KEY_ID ${literal(setting("NOVALAKE_S3_ACCESS_KEY", "novalake"))}, ` +
      `SECRET ${literal(setting("NOVALAKE_S3_SECRET_KEY", "novalake123"))}, ` +
      `ENDPOINT ${literal(s3.host)}, URL_STYLE 'path', USE_SSL ${s3.protocol === "https:"}, ` +
      `REGION ${literal(setting("NOVALAKE_S3_REGION", "us-east-1"))})`,
    `ATTACH 'novalake' AS novalake (TYPE iceberg, ENDPOINT ${literal(`${catalogRoot}/${encodeURIComponent(ref)}`)}, ` +
      "AUTHORIZATION_TYPE 'none', ACCESS_DELEGATION_MODE 'none', READ_ONLY)",
  ].join(";\n");

// Cube keeps one driver per orchestrator id and one compiled model and cache per app id: both follow the ref,
// or every environment would read through the first driver created (main).
const appId = ({ securityContext }) => `novalake_${refOf(securityContext)}`;

module.exports = {
  contextToAppId: appId,
  contextToOrchestratorId: appId,
  driverFactory: ({ securityContext }) => ({ type: "duckdb", initSql: initSql(refOf(securityContext)) }),
};
