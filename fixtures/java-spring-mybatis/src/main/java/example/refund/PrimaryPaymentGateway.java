package example.refund;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

@Component
@ConditionalOnProperty(name = "payment.gateway", havingValue = "primary")
public final class PrimaryPaymentGateway implements PaymentGateway {
    @Override
    public String accept(RefundRequest request) {
        return "primary-accepted-" + request.requestNo();
    }
}
