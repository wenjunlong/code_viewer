SELECT refund_id, request_no
FROM business.refund
WHERE status = 'PENDING';

UPDATE business.refund
SET status = 'REVIEWED'
WHERE refund_id = 42;
