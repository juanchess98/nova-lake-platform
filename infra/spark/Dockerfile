# Module 4 (ADR-012): Java 17 base with Python 3.11 in /opt/venv. Current Dagster releases need Python >= 3.11,
# and Spark requires the driver (a Dagster run) and the workers to use the same Python minor version, so every
# NovaLake runtime image derives from this one.
# Module 5 (ADR-013): Spark 3.5.10 + Iceberg 1.12.0. Iceberg talks to Nessie through Iceberg REST and to MinIO
# through S3FileIO (iceberg-aws-bundle), so the Nessie client jar and the Hadoop S3A jars are no longer needed.
# DuckDB and its Iceberg extensions are installed at build time so queries work without downloads at runtime.
# Module 6: Python 3.11 is a standalone build installed by uv (pinned) instead of the deadsnakes PPA, whose
# Launchpad endpoints made builds fail when they were unreachable.
# Module 7 (ADR-018): the MCP Python SDK, so the platform MCP server runs on the same image and Python.
# Module 8 (ADR-019): Spark's Kafka source (jars matching Spark 3.5.10: kafka-clients 3.4.1, commons-pool2 2.11.1)
# and kafka-python, which reads topic offsets for the CDC jobs and the MCP server without Spark.
FROM apache/spark:3.5.10-scala2.12-java17-python3-ubuntu AS spark

ARG ICEBERG_VERSION=1.12.0
ARG DUCKDB_VERSION=2.0.1
ARG UV_VERSION=0.13.10
ARG PYTHON_VERSION=3.11
ARG MAVEN=https://repo1.maven.org/maven2/org/apache/iceberg
ARG MAVEN_ROOT=https://repo1.maven.org/maven2
ARG SPARK_VERSION=3.5.10

ENV DUCKDB_EXTENSION_DIRECTORY=/opt/duckdb/extensions
ENV UV_PYTHON_INSTALL_DIR=/opt/python

USER root

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && python3 -m pip install --no-cache-dir "uv==${UV_VERSION}" \
    && uv python install "${PYTHON_VERSION}" \
    && uv venv /opt/venv --python "${PYTHON_VERSION}" --seed \
    && chmod -R a+rX /opt/python \
    && /opt/venv/bin/pip install --no-cache-dir \
      pytest==8.3.5 pyyaml==6.0.2 dagster-pipes==1.13.31 duckdb==${DUCKDB_VERSION} \
      openlineage-python==1.55.0 mcp==2.3.0 kafka-python==3.0.13 \
    && curl -fL "${MAVEN}/iceberg-spark-runtime-3.5_2.12/${ICEBERG_VERSION}/iceberg-spark-runtime-3.5_2.12-${ICEBERG_VERSION}.jar" \
      -o "/opt/spark/jars/iceberg-spark-runtime-3.5_2.12-${ICEBERG_VERSION}.jar" \
    && curl -fL "${MAVEN}/iceberg-aws-bundle/${ICEBERG_VERSION}/iceberg-aws-bundle-${ICEBERG_VERSION}.jar" \
      -o "/opt/spark/jars/iceberg-aws-bundle-${ICEBERG_VERSION}.jar" \
    && curl -fL "${MAVEN_ROOT}/org/apache/spark/spark-sql-kafka-0-10_2.12/${SPARK_VERSION}/spark-sql-kafka-0-10_2.12-${SPARK_VERSION}.jar" \
      -o "/opt/spark/jars/spark-sql-kafka-0-10_2.12-${SPARK_VERSION}.jar" \
    && curl -fL "${MAVEN_ROOT}/org/apache/spark/spark-token-provider-kafka-0-10_2.12/${SPARK_VERSION}/spark-token-provider-kafka-0-10_2.12-${SPARK_VERSION}.jar" \
      -o "/opt/spark/jars/spark-token-provider-kafka-0-10_2.12-${SPARK_VERSION}.jar" \
    && curl -fL "${MAVEN_ROOT}/org/apache/kafka/kafka-clients/3.4.1/kafka-clients-3.4.1.jar" \
      -o "/opt/spark/jars/kafka-clients-3.4.1.jar" \
    && curl -fL "${MAVEN_ROOT}/org/apache/commons/commons-pool2/2.11.1/commons-pool2-2.11.1.jar" \
      -o "/opt/spark/jars/commons-pool2-2.11.1.jar" \
    && /opt/venv/bin/python -c "import duckdb; con = duckdb.connect(config={'extension_directory': '${DUCKDB_EXTENSION_DIRECTORY}'}); [con.install_extension(e) for e in ('iceberg', 'httpfs', 'avro')]" \
    && chmod -R a+rX /opt/duckdb \
    && ln -sf /opt/venv/bin/python /usr/local/bin/python \
    && python3 -m pip uninstall -y uv \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

ENV PATH=/opt/venv/bin:$PATH
ENV PYSPARK_PYTHON=/opt/venv/bin/python
ENV PYSPARK_DRIVER_PYTHON=/opt/venv/bin/python

USER spark

# Dagster webserver and daemon. Runs launched here submit Spark applications in client mode, so the
# Spark driver runs in this container with the same Python and jars as the workers.
FROM spark AS dagster

USER root

RUN /opt/venv/bin/pip install --no-cache-dir \
    dagster==1.13.31 \
    dagster-webserver==1.13.31 \
    dagster-postgres==0.29.31 \
    jinja2==3.1.6 \
    httpx==0.29.0 \
    markdown-it-py==4.0.0 \
    && mkdir -p /opt/dagster/home \
    && chown -R spark:spark /opt/dagster

ENV DAGSTER_HOME=/opt/dagster/home

USER spark

# Notebook lab (profile `lab`): JupyterLab on the same Python as the workers.
FROM spark AS lab

USER root

COPY infra/lab/pyspark_novalake_kernel.json /tmp/pyspark_novalake_kernel.json

RUN /opt/venv/bin/pip install --no-cache-dir \
    pyspark==3.5.10 \
    jupyterlab==4.2.5 \
    ipykernel==6.29.5 \
    pandas==2.2.3 \
    matplotlib==3.9.2 \
    && mkdir -p /home/spark/.local/share/jupyter/runtime \
    && mkdir -p /home/spark/.local/share/jupyter/kernels/pyspark-novalake \
    && mkdir -p /home/spark/.jupyter \
    && cp /tmp/pyspark_novalake_kernel.json /home/spark/.local/share/jupyter/kernels/pyspark-novalake/kernel.json \
    && chown -R spark:root /home/spark

USER spark
WORKDIR /opt/novalake/notebooks
ENV HOME=/home/spark

ENTRYPOINT ["/bin/bash", "-lc"]
CMD ["jupyter lab --ip=0.0.0.0 --port=8888 --no-browser --ServerApp.token='' --ServerApp.password='' --ServerApp.root_dir=/opt/novalake/notebooks"]
