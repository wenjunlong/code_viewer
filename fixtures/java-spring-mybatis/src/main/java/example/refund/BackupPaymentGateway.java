package example.refund;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

@Component
@ConditionalOnProperty(name = "payment.gateway", havingValue = "backup")
public final class BackupPaymentGateway implements PaymentGateway {
    @Override
    public String accept(RefundRequest request) {
        return "backup-accepted-" + request.requestNo();
    }
}
