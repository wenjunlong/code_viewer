package example.refund;

import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/refunds")
public final class RefundController {
    private final RefundService service;
    private final MissingDependencyCaller missingDependencyCaller;

    public RefundController(
        RefundService service,
        MissingDependencyCaller missingDependencyCaller
    ) {
        this.service = service;
        this.missingDependencyCaller = missingDependencyCaller;
    }

    @PostMapping
    public RefundReceipt create(@RequestBody RefundRequest request) {
        return service.requestRefund(request);
    }

    @PostMapping("/{acceptanceId}/settle")
    public void settle(String acceptanceId) {
        missingDependencyCaller.settle(acceptanceId);
    }
}
