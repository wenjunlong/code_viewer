package example.refund;

public final class MissingDependencyCaller {
    private final ExternalSettlementContract missingContract;

    public MissingDependencyCaller(ExternalSettlementContract missingContract) {
        this.missingContract = missingContract;
    }

    public void settle(String acceptanceId) {
        missingContract.confirm(acceptanceId);
    }
}
