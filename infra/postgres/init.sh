#!/bin/sh
# Runs once, when the data volume is first created.
set -eu
psql -v ON_ERROR_STOP=1 -v ro_password="$SOURCE_RO_PASSWORD" --username "$POSTGRES_USER" --dbname postgres <<'SQL'
CREATE DATABASE platform;
CREATE DATABASE mlflow;
CREATE DATABASE source;
CREATE ROLE source_reader LOGIN PASSWORD :'ro_password';
\connect source
GRANT USAGE ON SCHEMA public TO source_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO source_reader;
SQL
