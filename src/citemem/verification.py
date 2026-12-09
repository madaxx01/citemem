"""Explicit host-gated verification policy validation."""

from .exceptions import RevisionConflictError, ValidationError, VerificationRejectedError


def _fields(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields.split()):
        raise ValidationError("invalid verification fields")


def validate_verification_input(subject, key, expected_revision, verifier, reason, evidence, scoped_sources, current):
    for name, value in (("subject", subject), ("key", key), ("verifier", verifier)):
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"{name} must be a nonempty string")
    if not isinstance(reason, str):
        raise ValidationError("reason must be a string")
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValidationError("expected_revision must be an integer >= 1")
    if not isinstance(evidence, list) or not evidence:
        raise ValidationError("nonempty verification evidence required")
    if current is None or current["revision"] != expected_revision:
        raise RevisionConflictError("revision conflict")
    if current["kind"] != "fact":
        raise ValidationError("only asserted facts can be verified; hypotheses cannot become verified")
    if current["status"] != "asserted":
        raise ValidationError("only asserted facts can be verified")
    sources = {s["source_id"]: s for s in scoped_sources}
    resolved = []
    seen_evidence = set()
    for item in evidence:
        _fields(item, "source_id quote")
        if not isinstance(item["source_id"], str) or item["source_id"] not in sources:
            raise ValidationError("evidence source outside scoped snapshot")
        source = sources[item["source_id"]]
        if source["subject"] != subject:
            raise ValidationError("evidence subject mismatch")
        if not isinstance(item["quote"], str) or not item["quote"].strip() or item["quote"] not in source["text"]:
            raise ValidationError("evidence quote is not a source substring")
        ev_key = (item["source_id"], item["quote"])
        if ev_key in seen_evidence:
            raise ValidationError("duplicate verification evidence entry")
        seen_evidence.add(ev_key)
        if source["origin"] not in {"user", "tool"}:
            raise ValidationError("generated claims cannot verify observations")
        if source["observed_at"] < current["observed_at"]:
            raise ValidationError("stale verification evidence cannot verify newer asserted fact")
        resolved.append(dict(
            item,
            origin=source["origin"],
            observed_at=source["observed_at"],
            seq=source["seq"],
        ))
    return resolved


def validate_policy_decision(decision):
    _fields(decision, "approved reason")
    if type(decision["approved"]) is not bool:
        raise ValidationError("verification policy decision 'approved' must be a bool")
    if not isinstance(decision["reason"], str) or not decision["reason"].strip():
        raise ValidationError("verification policy decision 'reason' must be a nonempty string")
    if decision["approved"] is not True:
        raise VerificationRejectedError(f"verification policy rejected: {decision['reason']}")
    return decision
