# Module 10 (ADR-022): Apache Superset, the BI layer, from the official image. It runs no platform Python code,
# so it is not a stage of infra/spark/Dockerfile. The official image has no Postgres driver: psycopg2 serves both
# Superset's metadata database and its only data connection, Cube's SQL API (Postgres protocol).
FROM apache/superset:6.1.0

USER root
RUN uv pip install --python /app/.venv/bin/python --no-cache psycopg2-binary==2.9.10
COPY superset_config.py /app/pythonpath/superset_config.py
COPY bootstrap.py /app/novalake_bootstrap.py
USER superset

ENTRYPOINT ["/app/.venv/bin/python", "/app/novalake_bootstrap.py", "start"]
