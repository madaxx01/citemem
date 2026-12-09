"""Strict provider contract; quotes establish provenance, not real-world truth."""

from .exceptions import ValidationError


def _fields(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields.split()):
        raise ValidationError("invalid response fields")


def validate_response(answer, new, overlap):
    _fields(answer, "complete processed_ids changes")
    if answer["complete"] is not True or answer["processed_ids"] != [s["source_id"] for s in new]:
        raise ValidationError("response must completely acknowledge the ordered new sources")
    if not isinstance(answer["changes"], list):
        raise ValidationError("changes must be a list")
    result = []
    identities = set()
    for item in answer["changes"]:
        item = validate_change(item, new, overlap)
        identity = (item["subject"], item["key"])
        if identity in identities:
            raise ValidationError("duplicate change")
        identities.add(identity)
        result.append(item)
    return result


def validate_change(item, new, overlap):
    _fields(item, "key subject text kind status expected_revision evidence")
    for field in ("key", "subject", "text"):
        if not isinstance(item[field], str) or not item[field].strip():
            raise ValidationError(f"{field} must be nonempty text")
    if type(item["expected_revision"]) is not int or item["expected_revision"] < 0:
        raise ValidationError("expected_revision must be a nonnegative integer")
    if (item["kind"], item["status"]) not in (
        ("hypothesis", "tentative"), ("hypothesis", "refuted"),
        ("fact", "asserted"), ("fact", "refuted"),
    ):
        raise ValidationError("invalid kind/status; verified requires a separate verification policy")
    if not isinstance(item["evidence"], list) or not item["evidence"]:
        raise ValidationError("nonempty evidence required")
    sources = {s["source_id"]: s for s in new + overlap}
    new_ids = {s["source_id"] for s in new}
    evidence = []
    seen_evidence = set()
    for e in item["evidence"]:
        _fields(e, "source_id quote")
        if not isinstance(e["source_id"], str) or e["source_id"] not in sources:
            raise ValidationError("evidence source outside scoped snapshot")
        source = sources[e["source_id"]]
        if source["subject"] != item["subject"]:
            raise ValidationError("evidence subject mismatch")
        if not isinstance(e["quote"], str) or not e["quote"].strip() or e["quote"] not in source["text"]:
            raise ValidationError("evidence quote is not a source substring")
        ev_key = (e["source_id"], e["quote"])
        if ev_key in seen_evidence:
            raise ValidationError("duplicate evidence entry")
        seen_evidence.add(ev_key)
        if (item["kind"] == "fact" or item["status"] == "refuted") and source["origin"] not in {"user", "tool"}:
            raise ValidationError("generated claims cannot verify or refute observations")
        evidence.append(dict(e, origin=source["origin"], observed_at=source["observed_at"], seq=source["seq"]))
    fresh = [e for e in evidence if e["source_id"] in new_ids]
    if not fresh:
        raise ValidationError("change requires new source support; overlap is context only")
    has_new_quote = True
    if item["kind"] == "fact" and item["status"] == "asserted":
        matching = [e for e in evidence if item["text"] == e["quote"]]
        if not matching:
            raise ValidationError("asserted facts must be direct new evidence quotes")
        # Exact-current acknowledgement can span a checkpoint. Keep validating
        # all provenance here; enforce the NEW quote requirement for mutations
        # only, after the transactional current-state acknowledgement check.
        fresh = [e for e in matching if e["source_id"] in new_ids]
        has_new_quote = bool(fresh)
        fresh = fresh or matching
    timed = fresh
    if item["kind"] == "hypothesis":
        # Generated timestamps describe speculation, not observational authority.
        timed = [e for e in evidence if e["origin"] in {"user", "tool"}] or fresh
    return dict(item, evidence=evidence, observed_at=max(e["observed_at"] for e in timed),
                has_new_quote=has_new_quote,
                has_new_observation=any(e["origin"] in {"user", "tool"} for e in fresh))
