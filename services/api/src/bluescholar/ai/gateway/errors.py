"""Gateway errors. Jobs react to these: BudgetExceeded and InvalidKey pause the
grading run; RateLimited is retried with backoff; the rest fail the call."""


class GatewayError(Exception):
    pass


class BudgetExceeded(GatewayError):
    """Monthly cap reached (platform.usage_budget)."""


class NoCredential(GatewayError):
    """The college has no active LLM key."""


class InvalidKey(GatewayError):
    """Provider returned 401/403; the credential is now marked invalid."""


class RateLimited(GatewayError):
    def __init__(self, msg: str = "rate limited", retry_after: float | None = None) -> None:
        super().__init__(msg)
        self.retry_after = retry_after


class QuotaExhausted(GatewayError):
    """Provider quota / billing error: pause like an invalid key."""


class ProviderError(GatewayError):
    pass
