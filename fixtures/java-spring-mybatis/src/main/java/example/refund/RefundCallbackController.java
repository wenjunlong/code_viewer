package example.refund;

import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/refund-callbacks")
public final class RefundCallbackController {
    private final RefundService service;

    public RefundCallbackController(RefundService service) {
        this.service = service;
    }

    @PostMapping("/{acceptanceId}/{status}")
    public void complete(
        @PathVariable String acceptanceId,
        @PathVariable String status
    ) {
        service.applyCallback(acceptanceId, status);
    }
}
