"""Public typing Protocols and TypedDict contracts (stdlib-only)."""
from __future__ import annotations

from typing import Any, Literal, NotRequired, Protocol, Sequence, TypedDict


Origin = Literal["user", "tool", "agent", "persona"]
RecordKind = Literal["hypothesis", "fact"]
RecordStatus = Literal["tentative", "asserted", "verified", "refuted"]
ArtifactKind = Literal["subject_profile", "summary"]
RetrievalMode = Literal["lexical", "semantic", "hybrid"]


class EvidenceInput(TypedDict):
    source_id: str
    quote: str


class EvidenceRecord(TypedDict):
    source_id: str
    quote: str
    origin: Origin
    observed_at: float
    seq: int


class SourceRecord(TypedDict):
    seq: int
    namespace: str
    source_id: str
    text: str
    subject: str
    origin: Origin
    observed_at: float


class VerificationMetadata(TypedDict):
    verifier: str
    reason: str
    policy_reason: str
    verified_at: float


class MemoryRecord(TypedDict):
    namespace: str
    subject: str
    key: str
    revision: int
    text: str
    kind: RecordKind
    status: RecordStatus
    observed_at: float
    evidence: list[EvidenceRecord]
    verification: NotRequired[VerificationMetadata]
    superseded: NotRequired[bool]


class ChangeInput(TypedDict):
    key: str
    subject: str
    text: str
    kind: RecordKind
    status: Literal["tentative", "asserted", "refuted"]
    expected_revision: int
    evidence: list[EvidenceInput]


class CompletionRequest(TypedDict):
    namespace: str
    new_sources: list[SourceRecord]
    overlap: list[SourceRecord]
    overlap_context_only: Literal[True]
    current: list[MemoryRecord]
    current_omitted: int


class CompletionResponse(TypedDict):
    complete: Literal[True]
    processed_ids: list[str]
    changes: list[ChangeInput]


class VerificationPolicyRequest(TypedDict):
    namespace: str
    subject: str
    key: str
    current: MemoryRecord
    history: list[MemoryRecord]
    evidence: list[EvidenceRecord]
    verifier: str
    reason: str


class VerificationDecision(TypedDict):
    approved: bool
    reason: str


class ArtifactDependency(TypedDict):
    subject: str
    key: str
    revision: int


class ArtifactDescriptor(TypedDict):
    kind: ArtifactKind
    artifact_key: str
    subject: str | None
    version: int
    observed_at: float


class ArtifactRecord(TypedDict):
    namespace: str
    kind: ArtifactKind
    artifact_key: str
    subject: str | None
    version: int
    text: str
    dependencies: list[ArtifactDependency]
    source_checkpoint: int
    source_generation: int
    observed_at: float
    stale: bool
    invalidated_reason: str | None


class SummaryRequest(TypedDict):
    namespace: str
    kind: ArtifactKind
    artifact_key: str
    subject: str | None
    records: list[MemoryRecord]
    records_omitted: int
    checkpoint: int
    generation: int


class SummaryResponse(TypedDict):
    complete: Literal[True]
    text: str
    based_on: list[ArtifactDependency]


class ContextResult(TypedDict):
    namespace: str
    checkpoint: int
    pending: int
    latest_source_observed_at: float | None
    latest_consumed_source_observed_at: float | None
    counter: str
    derived_artifacts: list[ArtifactDescriptor]
    omitted: int
    omitted_artifacts: int
    stale_artifacts: int
    unindexed_records: int
    degraded: bool
    metadata_omitted: bool
    text: str
    count: int


class EmbeddingStatus(TypedDict):
    namespace: str
    model_name: str
    current_records: int
    indexed_current: int
    pending_current: int
    other_models: list[str]


class ReindexReport(TypedDict):
    namespace: str
    model_name: str
    indexed: int
    pruned_superseded: int
    dropped_old_models: int


class PruneReport(TypedDict):
    namespace: str
    before_observed_at: float
    deleted_sources: int
    skipped_referenced: int
    skipped_pending: int


class EraseSubjectReport(TypedDict):
    namespace: str
    subject: str
    deleted_sources: int
    deleted_revisions: int
    deleted_verifications: int
    deleted_artifacts: int
    invalidated_artifacts: int
    deleted_embeddings: int


class EraseNamespaceReport(TypedDict):
    namespace: str
    deleted_sources: int
    deleted_revisions: int
    deleted_verifications: int
    deleted_artifacts: int
    deleted_embeddings: int


class CompletionFn(Protocol):
    def __call__(self, request: CompletionRequest) -> CompletionResponse: ...


class TokenCounterFn(Protocol):
    def __call__(self, text: str) -> int: ...


class VerificationPolicyFn(Protocol):
    def __call__(self, request: VerificationPolicyRequest) -> VerificationDecision: ...


class SummarizerFn(Protocol):
    def __call__(self, request: SummaryRequest) -> SummaryResponse: ...


class EmbedderFn(Protocol):
    def __call__(self, text: str) -> Sequence[float]: ...


__all__ = [
    "ArtifactDependency",
    "ArtifactDescriptor",
    "ArtifactKind",
    "ArtifactRecord",
    "ChangeInput",
    "CompletionFn",
    "CompletionRequest",
    "CompletionResponse",
    "ContextResult",
    "EmbedderFn",
    "EmbeddingStatus",
    "EraseNamespaceReport",
    "EraseSubjectReport",
    "EvidenceInput",
    "EvidenceRecord",
    "MemoryRecord",
    "Origin",
    "PruneReport",
    "RecordKind",
    "RecordStatus",
    "ReindexReport",
    "RetrievalMode",
    "SourceRecord",
    "SummarizerFn",
    "SummaryRequest",
    "SummaryResponse",
    "TokenCounterFn",
    "VerificationDecision",
    "VerificationMetadata",
    "VerificationPolicyFn",
    "VerificationPolicyRequest",
]
