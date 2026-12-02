package example.refund;

import java.math.BigDecimal;

public record RefundRequest(long orderId, BigDecimal amount, String requestNo) {}
