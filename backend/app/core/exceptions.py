from __future__ import annotations


class NovexException(Exception):
    """Base exception for all Novex application errors."""


class NotFoundError(NovexException):
    """Resource not found (HTTP 404)."""


class ConflictError(NovexException):
    """Resource already exists (HTTP 409)."""


class ValidationError(NovexException):
    """Business-logic validation failed (HTTP 422)."""


class UnauthorizedError(NovexException):
    """Authentication required or credentials invalid (HTTP 401)."""


class ForbiddenError(NovexException):
    """Authenticated user lacks permission (HTTP 403)."""


class TooManyRequestsError(NovexException):
    """Too many attempts, try later (HTTP 429). retry_after — seconds."""

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after
