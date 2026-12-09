"""Strict validation for derived artifacts (subject profiles and summaries)."""

from .exceptions import ValidationError


def _fields(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields.split()):
        raise ValidationError("invalid summary fields")


def validate_summary_params(subject, key, kind, max_records, max_chars):
    for name, value, minimum in (("max_records", max_records, 1), ("max_chars", max_chars, 1)):
        if type(value) is not int or value < minimum:
            raise ValidationError(f"{name} must be an integer >= {minimum}")
    if subject is not None and (not isinstance(subject, str) or not subject.strip()):
        raise ValidationError("subject must be None or a nonempty string")
    if kind is None:
        kind = "subject_profile" if subject is not None else "summary"
    if kind not in ("subject_profile", "summary"):
        raise ValidationError("kind must be 'subject_profile' or 'summary'")
    if kind == "subject_profile" and subject is None:
        raise ValidationError("subject_profile requires a nonempty subject")
    if key is None:
        artifact_key = subject if subject is not None else "namespace"
    else:
        if not isinstance(key, str) or not key.strip():
            raise ValidationError("artifact key must be a nonempty string")
        artifact_key = key
    return kind, artifact_key


def validate_summary_response(answer, records):
    _fields(answer, "complete text based_on")
    if answer["complete"] is not True:
        raise ValidationError("summary response must set complete=True")
    if not isinstance(answer["text"], str) or not answer["text"].strip():
        raise ValidationError("summary text must be a nonempty string")
    if not isinstance(answer["based_on"], list) or not answer["based_on"]:
        raise ValidationError("summary must cite nonempty based_on dependencies")
    index = {(r["subject"], r["key"], r["revision"]): r for r in records}
    seen = set()
    dependencies = []
    matched = []
    for dep in answer["based_on"]:
        _fields(dep, "subject key revision")
        if (not isinstance(dep["subject"], str) or not isinstance(dep["key"], str)
                or type(dep["revision"]) is not int):
            raise ValidationError("invalid based_on dependency fields")
        identity = (dep["subject"], dep["key"], dep["revision"])
        if identity not in index:
            raise ValidationError("based_on dependency outside scoped snapshot records")
        if identity in seen:
            raise ValidationError("duplicate based_on dependency")
        seen.add(identity)
        dependencies.append(dict(subject=dep["subject"], key=dep["key"], revision=dep["revision"]))
        matched.append(index[identity])
    return dict(
        text=answer["text"],
        dependencies=dependencies,
        observed_at=max(r["observed_at"] for r in matched),
    )
