FROM docker.io/library/python:3.11-slim
RUN pip install --no-cache-dir mlflow==3.19.0 boto3 psycopg2-binary
RUN useradd --uid 1000 --create-home app
USER 1000
