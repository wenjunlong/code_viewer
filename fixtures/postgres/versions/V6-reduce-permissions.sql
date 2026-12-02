REVOKE USAGE ON SCHEMA reporting FROM a_system_catalog_reader;
REVOKE EXECUTE ON FUNCTION business.validate_refund_status() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION business.validate_refund_status() FROM a_system_catalog_reader;
