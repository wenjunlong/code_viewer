package example.refund;

import java.math.BigDecimal;

public record RefundReceipt(
    long id,
    long orderId,
    BigDecimal amount,
    String requestNo,
    String status,
    String acceptanceId
) {}
