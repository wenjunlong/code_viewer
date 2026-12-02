CREATE ROLE a_system_catalog_reader
    LOGIN
    PASSWORD 'catalog-reader-acceptance-only'
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE
    NOINHERIT
    NOREPLICATION;

DO $$
BEGIN
    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO a_system_catalog_reader',
        current_database()
    );
END;
$$;

REVOKE ALL PRIVILEGES ON SCHEMA business FROM PUBLIC;
GRANT USAGE ON SCHEMA business TO a_system_catalog_reader;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA business FROM PUBLIC;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA business FROM a_system_catalog_reader;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA business FROM a_system_catalog_reader;
REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA business FROM a_system_catalog_reader;

ALTER DEFAULT PRIVILEGES IN SCHEMA business
    REVOKE ALL PRIVILEGES ON TABLES FROM a_system_catalog_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA business
    REVOKE ALL PRIVILEGES ON SEQUENCES FROM a_system_catalog_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA business
    REVOKE ALL PRIVILEGES ON FUNCTIONS FROM a_system_catalog_reader;
