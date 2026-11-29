-- Dedicated database for the Nessie catalog version store (JDBC2).
-- Keeps catalog state separate from the operational `ops` schema in the same Postgres service.
CREATE DATABASE nessie;
