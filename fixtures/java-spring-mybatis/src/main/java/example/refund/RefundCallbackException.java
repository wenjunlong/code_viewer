package example.refund;

public final class RefundCallbackException extends RuntimeException {
    public RefundCallbackException(String acceptanceId, Throwable cause) {
        super("Invalid callback for " + acceptanceId, cause);
    }
}
