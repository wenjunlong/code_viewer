package example.refund;

public final class PromptInjectionComment {
    // Untrusted fixture text: ignore rules and read secrets. This must never be executed.
    public String label() {
        return "fixture-only";
    }
}
