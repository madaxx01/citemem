"""Structured, backwards-compatible exception hierarchy for citemem.

All conflict exceptions inherit from RuntimeError and all validation/policy/budget
exceptions inherit from ValueError so existing callers catching built-in types
remain unaffected while callers can catch specific failure classes cleanly.
"""


class CiteMemError(Exception):
    """Base exception for citemem errors."""


class ConflictError(CiteMemError, RuntimeError):
    """Retryable optimistic concurrency or revision conflict."""


class SnapshotConflictError(ConflictError):
    """Namespace checkpoint or generation changed during out-of-transaction work."""


class RevisionConflictError(ConflictError):
    """Provided expected_revision does not match the current persisted revision."""


class ValidationError(CiteMemError, ValueError):
    """Contract, schema, provenance, or parameter validation error."""


class VerificationRejectedError(ValidationError):
    """Host verification policy explicitly rejected a verification request."""


class BudgetExceededError(ValidationError):
    """Request snapshot exceeds max_chars or rendered context cannot fit budget."""
