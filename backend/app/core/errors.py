"""Application error hierarchy.

Every error carries a stable `code` so the API can emit a consistent envelope and the
frontend can branch without string matching. HTTP status is a property of the error
type, not something each route decides.
"""

from __future__ import annotations

from typing import Any, Optional


class ATEError(Exception):
    """Base class for all Automotive Truth Engine errors."""

    code: str = "ate_error"
    http_status: int = 500

    def __init__(self, message: str, *, details: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}

    def to_envelope(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            }
        }


# --- Client / request errors -------------------------------------------------


class ConfigurationError(ATEError):
    """The deployment is misconfigured and must not serve traffic.

    Raised at startup, never per-request. The platform refuses to run in a state
    where it cannot fully verify content, rather than starting and warning about it.

    `__str__` spells out every problem. A startup exception is often seen only as a
    one-line crash in a platform log — an operator who reads "cannot start with this
    configuration" and nothing else has to go hunting for what is actually missing.
    """

    code = "configuration_error"
    http_status = 503  # not 500: the service is unconfigured, not broken

    def __str__(self) -> str:
        problems = self.details.get("problems") or []
        if not problems:
            return self.message
        return self.message + "".join(f"\n  - {problem}" for problem in problems)


class ValidationError(ATEError):
    code = "validation_error"
    http_status = 422


class NotFoundError(ATEError):
    code = "not_found"
    http_status = 404


class ConflictError(ATEError):
    code = "conflict"
    http_status = 409


class UnsupportedFormatError(ATEError):
    """Ingestion was handed a format no registered parser claims."""

    code = "unsupported_format"
    http_status = 415


# --- Security ----------------------------------------------------------------


class AuthenticationError(ATEError):
    code = "authentication_failed"
    http_status = 401


class AuthorizationError(ATEError):
    code = "not_authorized"
    http_status = 403


class CrossTenantAccessError(ATEError):
    """Raised when code attempts to read one dealership's data while scoped to another.

    This is a hard stop, never a warning: mixing dealer data is the single most
    damaging failure mode this platform exists to prevent.
    """

    code = "cross_tenant_access_denied"
    http_status = 403


# --- Knowledge base ----------------------------------------------------------


class KnowledgeBaseError(ATEError):
    code = "knowledge_base_error"
    http_status = 500


class DealerNotFoundError(NotFoundError):
    code = "dealer_not_found"


class KnowledgeValidationError(KnowledgeBaseError):
    """A YAML file in `knowledge/` does not satisfy its schema."""

    code = "knowledge_validation_error"
    http_status = 422


# --- Pipeline ----------------------------------------------------------------


class IngestionError(ATEError):
    code = "ingestion_failed"
    http_status = 422


class ExtractionError(ATEError):
    code = "extraction_failed"


class RetrievalError(ATEError):
    code = "retrieval_failed"


class AdjudicationError(ATEError):
    """The LLM adjudicator failed or returned an unusable response.

    Callers must degrade to `NEEDS_HUMAN_REVIEW` rather than guessing an outcome.
    """

    code = "adjudication_failed"


class LLMProviderError(ATEError):
    code = "llm_provider_error"
    http_status = 502


class ExportError(ATEError):
    code = "export_failed"
