"""Typed domain exceptions for DOC2Drill."""


class Doc2DrillError(Exception):
    """Base exception class for DOC2Drill errors."""


class DatabaseOperationError(Doc2DrillError):
    """Raised when a database operation fails."""


class InvalidInputError(Doc2DrillError):
    """Raised when user input violates validation or size limits."""


class NotFoundError(Doc2DrillError):
    """Raised when a requested resource does not exist."""


class ConfigurationError(Doc2DrillError):
    """Raised when LLM API configuration is missing or incomplete."""


class ExternalServiceError(Doc2DrillError):
    """Raised when an external LLM provider call fails."""


class RateLimitError(Doc2DrillError):
    """Raised when an external LLM provider rate limit is exceeded."""


class AuthenticationError(Doc2DrillError):
    """Raised when external LLM API authentication fails."""
