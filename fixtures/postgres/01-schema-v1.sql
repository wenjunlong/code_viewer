CREATE SCHEMA IF NOT EXISTS business;

CREATE TABLE business.orders (
    id bigint PRIMARY KEY,
    tenant_id bigint NOT NULL DEFAULT 1,
    order_no text NOT NULL,
    paid_amount numeric(12, 2) NOT NULL CHECK (paid_amount >= 0),
    tags text[] NOT NULL DEFAULT '{}',
    paid_day date GENERATED ALWAYS AS ((created_at AT TIME ZONE 'UTC')::date) STORED,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT orders_tenant_order_uk UNIQUE (tenant_id, order_no),
    CONSTRAINT orders_tenant_id_uk UNIQUE (tenant_id, id)
);

COMMENT ON TABLE business.orders IS 'Orders visible to the refund service';
COMMENT ON COLUMN business.orders.tags IS 'Search labels; never read as business rows during capture';

CREATE TABLE business.refund (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id bigint NOT NULL REFERENCES business.orders(id),
    amount numeric(12, 2) NOT NULL CHECK (amount > 0),
    request_no text NOT NULL,
    status text NOT NULL CHECK (status IN ('PENDING', 'ACCEPTED', 'SUCCEEDED', 'FAILED')),
    acceptance_id text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT refund_request_no_uk UNIQUE (request_no)
);

CREATE INDEX refund_order_created_idx
    ON business.refund(order_id, created_at DESC) INCLUDE (status);

CREATE UNIQUE INDEX refund_acceptance_id_uk
    ON business.refund(acceptance_id) WHERE acceptance_id IS NOT NULL;

CREATE INDEX refund_request_lower_idx
    ON business.refund((lower(request_no)));

CREATE TABLE business.refund_item (
    refund_id bigint NOT NULL,
    line_no integer NOT NULL,
    tenant_id bigint NOT NULL,
    order_id bigint NOT NULL,
    amount numeric(12, 2) NOT NULL CHECK (amount > 0),
    PRIMARY KEY (refund_id, line_no),
    CONSTRAINT refund_item_refund_fk FOREIGN KEY (refund_id)
        REFERENCES business.refund(id),
    CONSTRAINT refund_item_order_fk FOREIGN KEY (tenant_id, order_id)
        REFERENCES business.orders(tenant_id, id)
);

CREATE VIEW business.refund_summary AS
SELECT order_id, count(*) AS refund_count, sum(amount) AS refund_amount
FROM business.refund
GROUP BY order_id;

CREATE MATERIALIZED VIEW business.refund_status_totals AS
SELECT status, count(*) AS refund_count
FROM business.refund
GROUP BY status;

CREATE FUNCTION business.validate_refund_status()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RETURN NEW;
END;
$$;

CREATE TRIGGER refund_status_guard
BEFORE UPDATE OF status ON business.refund
FOR EACH ROW EXECUTE FUNCTION business.validate_refund_status();

CREATE SCHEMA IF NOT EXISTS reporting;
CREATE TABLE reporting.orders (
    id bigint PRIMARY KEY,
    source_system text NOT NULL
);

CREATE SCHEMA IF NOT EXISTS external_reference;
CREATE TABLE external_reference.merchant (
    id bigint PRIMARY KEY,
    display_name text NOT NULL
);

ALTER TABLE business.orders
    ADD COLUMN merchant_id bigint,
    ADD CONSTRAINT orders_external_merchant_fk
        FOREIGN KEY (merchant_id) REFERENCES external_reference.merchant(id);
