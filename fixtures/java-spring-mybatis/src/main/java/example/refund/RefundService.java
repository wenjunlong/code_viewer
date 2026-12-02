package example.refund;

import org.springframework.retry.annotation.Retryable;
import org.springframework.scheduling.annotation.Async;
import org.springframework.transaction.annotation.Transactional;

public final class RefundService {
    private final RefundMapper mapper;
    private final PaymentGateway gateway;

    public RefundService(RefundMapper mapper, PaymentGateway gateway) {
        this.mapper = mapper;
        this.gateway = gateway;
    }

    @Transactional
    @Retryable(maxAttempts = 2)
    public RefundReceipt requestRefund(RefundRequest request) {
        RefundReceipt existing = mapper.findByRequestNo(request.requestNo());
        if (existing != null) {
            return existing;
        }
        mapper.insert(request);
        String acceptanceId = gateway.accept(request);
        mapper.markAccepted(request.requestNo(), acceptanceId);
        // accepted 只表示第三方已经受理，最终结果由回调更新。
        return mapper.findByRequestNo(request.requestNo());
    }

    @Async
    public void applyCallback(String acceptanceId, String finalStatus) {
        try {
            mapper.updateFinalStatus(acceptanceId, finalStatus);
        } catch (IllegalArgumentException invalidStatus) {
            throw new RefundCallbackException(acceptanceId, invalidStatus);
        }
    }
}
