package example.refund;

public interface PaymentGateway {
    String accept(RefundRequest request);
}
