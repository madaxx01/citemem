"""Render whole records; count exactly what the host will receive."""
import json

from .exceptions import BudgetExceededError, ValidationError


def render(records, metadata, budget, counter, *, artifacts=(), stale_artifacts=0, unindexed_records=0):
    if type(budget) is not int or budget < 0:
        raise ValidationError("budget must be a nonnegative integer")

    def count(text):
        value = counter(text)
        if type(value) is not int or value < 0:
            raise ValidationError("counter must return a nonnegative integer")
        return value

    # Prefix selection is deterministic and does not assume additivity or a
    # monotonic tokenizer. Count the complete serialized candidate each time.
    # Authoritative records take priority over derived artifacts under tight budgets.
    artifacts = list(artifacts)
    serialized_records = [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records]
    serialized_artifacts = [json.dumps(a, ensure_ascii=False, sort_keys=True) for a in artifacts]
    artifact_descriptors = [
        dict(
            kind=a["kind"],
            artifact_key=a["artifact_key"],
            subject=a["subject"],
            version=a["version"],
            observed_at=a["observed_at"],
        )
        for a in artifacts
    ]
    candidates = []
    if artifacts:
        for art_size in range(len(artifacts), 0, -1):
            candidates.append((len(records), art_size))
    for rec_size in range(len(records), -1, -1):
        candidates.append((rec_size, 0))

    for rec_size, art_size in candidates:
        omitted = len(records) - rec_size
        omitted_artifacts = len(artifacts) - art_size
        meta = dict(
            metadata,
            derived_artifacts=artifact_descriptors[:art_size],
            omitted=omitted,
            omitted_artifacts=omitted_artifacts,
            stale_artifacts=stale_artifacts,
            unindexed_records=unindexed_records,
            degraded=bool(
                omitted or omitted_artifacts or stale_artifacts
                or unindexed_records or metadata["pending"]
            ),
            metadata_omitted=False,
        )
        body = serialized_records[:rec_size] + serialized_artifacts[:art_size]
        text = json.dumps(meta, ensure_ascii=False, sort_keys=True) + "\n" + "\n".join(body)
        measured = count(text)
        if measured <= budget:
            return dict(meta, text=text, count=measured)
    measured = count("")
    if measured > budget:
        raise BudgetExceededError("counter cannot represent empty context within budget")
    return dict(metadata, derived_artifacts=[], text="", count=measured,
                omitted=len(records), omitted_artifacts=len(artifacts),
                stale_artifacts=stale_artifacts, unindexed_records=unindexed_records,
                degraded=True, metadata_omitted=True)
