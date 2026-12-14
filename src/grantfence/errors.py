"""Stable, intentionally small error vocabulary for the initial broker."""


class GrantFenceError(Exception):
    code = "GRANTFENCE_ERROR"

    def __init__(self, message: str = "Request rejected.") -> None:
        super().__init__(message)


class AuthenticationError(GrantFenceError):
    code = "AUTHENTICATION_FAILED"


class AuthorityDenied(GrantFenceError):
    code = "AUTHORITY_DENIED"


class AuthorityRevoked(AuthorityDenied):
    code = "AUTHORITY_REVOKED"


class ScopeDenied(AuthorityDenied):
    code = "SCOPE_DENIED"


class InvalidRequest(GrantFenceError):
    code = "INVALID_REQUEST"


class IdempotencyConflict(GrantFenceError):
    code = "IDEMPOTENCY_CONFLICT"


class StaleSnapshot(GrantFenceError):
    code = "STALE_SNAPSHOT"


class NotFound(GrantFenceError):
    code = "NOT_FOUND"


class ResourceLimit(GrantFenceError):
    code = "RESOURCE_LIMIT"


class BrokerResponseError(GrantFenceError):
    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.status = status

