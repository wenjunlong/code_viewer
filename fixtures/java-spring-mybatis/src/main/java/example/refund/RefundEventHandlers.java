package example.refund;

import org.springframework.context.event.EventListener;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
public final class RefundEventHandlers {
    private volatile boolean running = true;

    @Scheduled(fixedDelayString = "${refund.reconcile-delay-ms:60000}")
    public void reconcileAcceptedRefunds() {
        inspectPending("scheduled");
    }

    @EventListener
    public void onRefundRequested(RefundRequest request) {
        inspectPending(request.requestNo());
    }

    public void consumeUntilStopped() {
        while (running) {
            inspectPending("message-loop");
        }
    }

    public void stop() {
        running = false;
    }

    private void inspectPending(String source) {
        if (source.isBlank()) {
            throw new IllegalArgumentException("source is required");
        }
    }
}
