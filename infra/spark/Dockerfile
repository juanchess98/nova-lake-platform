# Module 4 (ADR-012): Java 17 base with Python 3.11 in /opt/venv. Current Dagster releases need Python >= 3.11,
# and Spark requires the driver (a Dagster run) and the workers to use the same Python minor version, so every
# NovaLake runtime image derives from this one.
FROM apache/spark:3.5.1-scala2.12-java17-python3-ubuntu AS spark

ARG ICEBERG_VERSION=1.5.2
ARG ICEBERG_RUNTIME_JAR=iceberg-spark-runtime-3.5_2.12-${ICEBERG_VERSION}.jar
ARG NESSIE_SPARK_EXTENSIONS_VERSION=0.103.3
ARG NESSIE_SPARK_EXTENSIONS_JAR=nessie-spark-extensions-3.5_2.12-${NESSIE_SPARK_EXTENSIONS_VERSION}.jar
ARG HADOOP_AWS_VERSION=3.3.4
ARG AWS_JAVA_SDK_BUNDLE_VERSION=1.12.262

USER root

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    gnupg \
    software-properties-common \
    && add-apt-repository -y ppa:deadsnakes/ppa \
    && apt-get update \
    && apt-get install -y --no-install-recommends python3.11 python3.11-venv \
    && python3.11 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir pytest==8.3.5 pyyaml==6.0.2 dagster-pipes==1.13.31 \
    && curl -fL "https://repo1.maven.org/maven2/org/apache/iceberg/iceberg-spark-runtime-3.5_2.12/${ICEBERG_VERSION}/${ICEBERG_RUNTIME_JAR}" \
      -o "/opt/spark/jars/${ICEBERG_RUNTIME_JAR}" \
    && curl -fL "https://repo1.maven.org/maven2/org/projectnessie/nessie-integrations/nessie-spark-extensions-3.5_2.12/${NESSIE_SPARK_EXTENSIONS_VERSION}/${NESSIE_SPARK_EXTENSIONS_JAR}" \
      -o "/opt/spark/jars/${NESSIE_SPARK_EXTENSIONS_JAR}" \
    && curl -fL "https://repo1.maven.org/maven2/org/apache/hadoop/hadoop-aws/${HADOOP_AWS_VERSION}/hadoop-aws-${HADOOP_AWS_VERSION}.jar" \
      -o "/opt/spark/jars/hadoop-aws-${HADOOP_AWS_VERSION}.jar" \
    && curl -fL "https://repo1.maven.org/maven2/com/amazonaws/aws-java-sdk-bundle/${AWS_JAVA_SDK_BUNDLE_VERSION}/aws-java-sdk-bundle-${AWS_JAVA_SDK_BUNDLE_VERSION}.jar" \
      -o "/opt/spark/jars/aws-java-sdk-bundle-${AWS_JAVA_SDK_BUNDLE_VERSION}.jar" \
    && ln -sf /opt/venv/bin/python /usr/local/bin/python \
    && apt-get purge -y --auto-remove software-properties-common gnupg \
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
    && mkdir -p /opt/dagster/home \
    && chown -R spark:spark /opt/dagster

ENV DAGSTER_HOME=/opt/dagster/home

USER spark

# Notebook lab (profile `lab`): JupyterLab on the same Python as the workers.
FROM spark AS lab

USER root

COPY infra/lab/pyspark_novalake_kernel.json /tmp/pyspark_novalake_kernel.json

RUN /opt/venv/bin/pip install --no-cache-dir \
    pyspark==3.5.1 \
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
