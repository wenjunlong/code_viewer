package example.refund;

final class LineEndingFixture {
    static final String ESCAPED_SQL =
            "SELECT refund_id FROM business.refund WHERE note = \"quoted\"";

    private LineEndingFixture() {}
}
