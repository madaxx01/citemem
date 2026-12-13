"""SQLite journal and incremental evidence-backed memory. No implicit providers."""
from __future__ import annotations

from contextlib import contextmanager
import copy
import json
import math
import os
import sqlite3
from typing import Any, Iterator

from .artifacts import validate_summary_params, validate_summary_response
from .context import render
from .embeddings import cosine_similarity, embedding_text, validate_retrieval_options, validate_vector
from .exceptions import (
    BudgetExceededError,
    RevisionConflictError,
    SnapshotConflictError,
    ValidationError,
)
from .schema import get_schema_version, has_revisions_fts, migrate, rebuild_revisions_fts
from .types import (
    ArtifactKind,
    ArtifactRecord,
    ChangeInput,
    CompletionFn,
    ContextResult,
    EmbedderFn,
    EmbeddingStatus,
    EraseNamespaceReport,
    EraseSubjectReport,
    EvidenceInput,
    MemoryRecord,
    Origin,
    PruneReport,
    ReindexReport,
    RetrievalMode,
    SourceRecord,
    SummarizerFn,
    TokenCounterFn,
    VerificationPolicyFn,
)
from .validation import validate_change, validate_response
from .verification import validate_policy_decision, validate_verification_input


_CURRENT_REVISIONS_SELECT = """
    SELECT r.*,
           v.verifier AS _ver_verifier,
           v.reason AS _ver_reason,
           v.policy_reason AS _ver_policy_reason,
           v.verified_at AS _ver_verified_at
    FROM revisions r
    LEFT JOIN verifications v
      ON v.namespace = r.namespace
     AND v.subject = r.subject
     AND v.key = r.key
     AND v.revision = r.revision
    WHERE r.namespace = ?
      AND r.revision = (
          SELECT MAX(m.revision) FROM revisions m
          WHERE m.namespace = r.namespace AND m.subject = r.subject AND m.key = r.key
      )
"""


def _validate_timestamp(value: int | float, name: str = "observed_at") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{name} must be finite UTC Unix seconds")
    try:
        stored = float(value)
    except OverflowError:
        raise ValidationError(f"{name} must fit SQLite REAL losslessly") from None
    if not math.isfinite(stored) or stored != value:
        raise ValidationError(f"{name} must be finite UTC Unix seconds representable losslessly as SQLite REAL")
    return stored


class Memory:
    def __init__(
        self,
        path: str | os.PathLike[str],
        namespace: str,
        *,
        completion: CompletionFn | None = None,
        token_counter: TokenCounterFn,
        counter_name: str = "unverified injected counter",
        verification_policy: VerificationPolicyFn | None = None,
        summarizer: SummarizerFn | None = None,
        embedder: EmbedderFn | None = None,
        embedder_name: str = "unverified injected embedder",
        busy_timeout_ms: int = 5000,
        wal: bool = False,
    ) -> None:
        if not isinstance(namespace, str) or not namespace.strip():
            raise ValidationError("namespace must be nonempty")
        if not callable(token_counter):
            raise ValidationError("token_counter must be callable")
        if not isinstance(counter_name, str) or not counter_name.strip():
            raise ValidationError("counter_name must be nonempty")
        if not isinstance(embedder_name, str) or not embedder_name.strip():
            raise ValidationError("embedder_name must be nonempty")
        if type(busy_timeout_ms) is not int or busy_timeout_ms < 0:
            raise ValidationError("busy_timeout_ms must be an integer >= 0")
        if type(wal) is not bool:
            raise ValidationError("wal must be a bool")

        self.namespace = namespace
        self.completion = completion
        self.token_counter = token_counter
        self.counter_name = counter_name
        self.verification_policy = verification_policy
        self.summarizer = summarizer
        self.embedder = embedder
        self.embedder_name = embedder_name

        self._db = sqlite3.connect(path, isolation_level=None)
        try:
            self._db.row_factory = sqlite3.Row
            self._db.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
            # Enabled for forward-compatible schema constraints; core v0-compatible
            # tables omit FOREIGN KEY declarations so legacy databases upgrade cleanly.
            self._db.execute("PRAGMA foreign_keys=ON")
            if wal and os.fspath(path) != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            migrate(self._db)
            self._has_fts5 = has_revisions_fts(self._db)
            self._db.execute("INSERT OR IGNORE INTO scopes(namespace) VALUES (?)", (namespace,))
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> Memory:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _tx(self, *, immediate: bool = False, reuse: bool = False) -> Iterator[None]:
        if reuse and self._db.in_transaction:
            yield
            return
        self._db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise

    @property
    def schema_version(self) -> int:
        return get_schema_version(self._db)

    @property
    def fts5_enabled(self) -> bool:
        return self._has_fts5

    @property
    def checkpoint(self) -> int:
        return int(self._db.execute(
            "SELECT checkpoint FROM scopes WHERE namespace=?", (self.namespace,)
        ).fetchone()[0])

    def ingest(
        self,
        source_id: str,
        text: str,
        *,
        subject: str,
        origin: Origin,
        observed_at: int | float,
    ) -> bool:
        if any(not isinstance(s, str) or not s.strip() for s in (source_id, text, subject)):
            raise ValidationError("source ID, text, and subject must be nonempty strings")
        if origin not in ("user", "tool", "agent", "persona"):
            raise ValidationError("origin must be user, tool, agent, or persona")
        stored_time = _validate_timestamp(observed_at, "observed_at")
        values = (self.namespace, source_id, text, subject, origin, stored_time)
        with self._tx(immediate=True):
            old = self._db.execute(
                "SELECT namespace, source_id, text, subject, origin, observed_at "
                "FROM sources WHERE namespace=? AND source_id=?",
                values[:2],
            ).fetchone()
            if old is not None:
                if tuple(old) != values:
                    raise ValidationError("source ID collision")
                return False
            encoded_ascii = json.dumps(source_id)
            encoded_utf8 = json.dumps(source_id, ensure_ascii=False)
            for row in self._db.execute(
                "SELECT evidence FROM revisions WHERE namespace=? "
                "AND (instr(evidence, ?) > 0 OR instr(evidence, ?) > 0)",
                (self.namespace, encoded_ascii, encoded_utf8),
            ):
                if any(e["source_id"] == source_id for e in json.loads(row["evidence"])):
                    raise ValidationError("source ID collision with historical provenance")
            self._db.execute(
                "INSERT INTO sources(namespace,source_id,text,subject,origin,observed_at) VALUES (?,?,?,?,?,?)",
                values,
            )
            return True

    def process_pending(
        self,
        *,
        max_sources: int = 32,
        overlap: int = 4,
        max_current: int = 32,
        max_chars: int = 64000,
    ) -> int:
        for name, value, minimum in (
            ("max_sources", max_sources, 1),
            ("overlap", overlap, 0),
            ("max_current", max_current, 0),
            ("max_chars", max_chars, 1),
        ):
            if type(value) is not int or value < minimum:
                raise ValidationError(f"{name} must be an integer >= {minimum}")
        with self._tx():
            checkpoint, generation = self._db.execute(
                "SELECT checkpoint,generation FROM scopes WHERE namespace=?", (self.namespace,)
            ).fetchone()
            new = [dict(r) for r in self._db.execute(
                "SELECT * FROM sources WHERE namespace=? AND seq>? ORDER BY seq LIMIT ?",
                (self.namespace, checkpoint, max_sources),
            )]
            old = [dict(r) for r in self._db.execute(
                "SELECT * FROM sources WHERE namespace=? AND seq<=? ORDER BY seq DESC LIMIT ?",
                (self.namespace, checkpoint, overlap),
            )][::-1]
            subjects = {s["subject"] for s in new}
            current = [self._record(r) for r in self._current_rows(subjects=subjects)]
        if not new:
            return 0
        request = dict(
            namespace=self.namespace,
            new_sources=new,
            overlap=old,
            overlap_context_only=True,
            current=current[:max_current],
            current_omitted=max(0, len(current) - max_current),
        )
        if len(json.dumps(request, ensure_ascii=False)) > max_chars:
            raise BudgetExceededError("snapshot exceeds max_chars; reduce batch/overlap/current or raise explicit limit")
        if not callable(self.completion):
            raise ValidationError("completion callable required to process pending sources")
        answer = self.completion(copy.deepcopy(request))
        changes = validate_response(answer, new, old)
        with self._tx(immediate=True):
            state = self._db.execute(
                "SELECT checkpoint,generation FROM scopes WHERE namespace=?", (self.namespace,)
            ).fetchone()
            if tuple(state) != (checkpoint, generation):
                raise SnapshotConflictError("snapshot conflict; retry from fresh state")
            for item in changes:
                self._append_revision(item, acknowledge_current=True)
            self._db.execute(
                "UPDATE scopes SET checkpoint=?,generation=generation+1 WHERE namespace=?",
                (new[-1]["seq"], self.namespace),
            )
        return len(new)

    def _append_revision(self, item: dict[str, Any], *, acknowledge_current: bool = False) -> None:
        previous = self.history(item["subject"], item["key"])
        current = previous[-1] if previous else None
        revision = current["revision"] if current else 0
        # Extraction may acknowledge a pending source already explicitly applied.
        # Only the exact current payload qualifies, never a historical match.
        # Preserve its stored time: the pending subset may now differ, while
        # exact provenance (including every source timestamp) remains identical.
        if (
            acknowledge_current
            and current
            and item["expected_revision"] in (revision - 1, revision)
            and all(item[field] == current[field] for field in ("text", "kind", "status", "evidence"))
        ):
            return
        if not item["has_new_quote"]:
            raise ValidationError("asserted facts must be direct new evidence quotes")
        if item["expected_revision"] != revision:
            raise RevisionConflictError("revision conflict")
        if current:
            if item["kind"] != current["kind"]:
                raise ValidationError("kind cannot change; hypotheses cannot self-promote")
            if current["status"] == "verified" and item["status"] == "asserted":
                raise ValidationError("cannot downgrade verified fact to asserted; refute with newer evidence first")
            # Every cited source authorizes the mutation. Older context belongs
            # in the request overlap, not in a mutation's evidence bundle.
            floor = current["observed_at"]
            if item["kind"] == "hypothesis" and item["status"] == "refuted":
                # Observations may disprove later speculation. Preserve the
                # observational floor across generated-only revisions so they
                # cannot erase prior evidence and permit stale refutations.
                floor = max(
                    (e["observed_at"] for r in previous for e in r["evidence"] if e["origin"] in {"user", "tool"}),
                    default=None,
                )
            if floor is not None and any(e["observed_at"] <= floor for e in item["evidence"]):
                raise ValidationError("stale evidence cannot revise newer state")
            if (
                current["status"] == "refuted"
                and item["status"] == "tentative"
                and not item["has_new_observation"]
            ):
                raise ValidationError("reopening a refuted hypothesis requires new user/tool evidence")
        self._db.execute(
            "INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?)",
            (
                self.namespace,
                item["subject"],
                item["key"],
                revision + 1,
                item["text"],
                item["kind"],
                item["status"],
                item["observed_at"],
                json.dumps(item["evidence"]),
            ),
        )
        self._invalidate_artifacts(
            subject=item["subject"],
            key=item["key"],
            reason=f"revision:{item['subject']}:{item['key']}@rev{revision + 1}",
        )

    def revise(self, change: ChangeInput) -> MemoryRecord:
        evidence_items = change.get("evidence") if isinstance(change, dict) else None
        with self._tx(immediate=True):
            # Ordinary explicit corrections may cite consumed sources. Only
            # reopening requires an unconsumed observation, resolved under the
            # same write lock as the checkpoint and revision checks.
            cited_sources = self._sources_by_evidence(evidence_items)
            item = validate_change(change, cited_sources, [])
            checkpoint = self.checkpoint
            item["has_new_observation"] = any(
                e["seq"] > checkpoint and e["origin"] in {"user", "tool"}
                for e in item["evidence"]
            )
            self._append_revision(item)
            self._db.execute("UPDATE scopes SET generation=generation+1 WHERE namespace=?", (self.namespace,))
            return self.history(item["subject"], item["key"])[-1]

    def verify(
        self,
        subject: str,
        key: str,
        *,
        expected_revision: int,
        evidence: list[EvidenceInput],
        verifier: str,
        reason: str = "",
        verified_at: int | float | None = None,
    ) -> MemoryRecord:
        if not callable(self.verification_policy):
            raise ValidationError("verification_policy callable required to verify facts")
        explicit_verified_at = (
            _validate_timestamp(verified_at, "verified_at")
            if verified_at is not None else None
        )
        with self._tx():
            checkpoint, generation = self._db.execute(
                "SELECT checkpoint,generation FROM scopes WHERE namespace=?",
                (self.namespace,),
            ).fetchone()
            history = self.history(subject, key)
            current = history[-1] if history else None
            scoped_sources = self._sources_by_evidence(evidence)
        resolved_evidence = validate_verification_input(
            subject, key, expected_revision, verifier, reason,
            evidence, scoped_sources, current,
        )
        policy_request = dict(
            namespace=self.namespace,
            subject=subject,
            key=key,
            current=current,
            history=history,
            evidence=resolved_evidence,
            verifier=verifier,
            reason=reason,
        )
        decision = validate_policy_decision(self.verification_policy(copy.deepcopy(policy_request)))
        obs_at = max(e["observed_at"] for e in resolved_evidence)
        ver_at = explicit_verified_at if explicit_verified_at is not None else obs_at
        new_revision = expected_revision + 1
        with self._tx(immediate=True):
            state = self._db.execute(
                "SELECT checkpoint,generation FROM scopes WHERE namespace=?",
                (self.namespace,),
            ).fetchone()
            if tuple(state) != (checkpoint, generation):
                raise SnapshotConflictError("snapshot conflict; retry from fresh state")
            latest_history = self.history(subject, key)
            if not latest_history or latest_history[-1]["revision"] != expected_revision:
                raise RevisionConflictError("revision conflict")
            self._db.execute(
                "INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    self.namespace,
                    subject,
                    key,
                    new_revision,
                    current["text"],
                    "fact",
                    "verified",
                    obs_at,
                    json.dumps(resolved_evidence),
                ),
            )
            self._db.execute(
                "INSERT INTO verifications VALUES (?,?,?,?,?,?,?,?)",
                (
                    self.namespace,
                    subject,
                    key,
                    new_revision,
                    verifier,
                    reason,
                    decision["reason"],
                    ver_at,
                ),
            )
            self._invalidate_artifacts(
                subject=subject,
                key=key,
                reason=f"verified:{subject}:{key}@rev{new_revision}",
            )
            self._db.execute(
                "UPDATE scopes SET generation=generation+1 WHERE namespace=?",
                (self.namespace,),
            )
            return self.history(subject, key)[-1]

    def _sources_by_evidence(self, evidence_items: Any) -> list[SourceRecord]:
        if not isinstance(evidence_items, list):
            return []
        ids: list[str] = []
        seen: set[str] = set()
        for entry in evidence_items:
            if isinstance(entry, dict):
                sid = entry.get("source_id")
                if isinstance(sid, str) and sid not in seen:
                    seen.add(sid)
                    ids.append(sid)
        if not ids:
            return []
        rows: list[Any] = []
        chunk_size = 500
        for i in range(0, len(ids), chunk_size):
            chunk = ids[i:i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows.extend(dict(r) for r in self._db.execute(
                f"SELECT * FROM sources WHERE namespace=? AND source_id IN ({placeholders}) ORDER BY seq",
                [self.namespace, *chunk],
            ))
        rows.sort(key=lambda r: r["seq"])
        return rows

    def _current_rows(self, *, subjects: Any = None) -> list[sqlite3.Row]:
        if subjects is None:
            return list(self._db.execute(
                _CURRENT_REVISIONS_SELECT + " ORDER BY r.observed_at DESC, r.subject, r.key",
                (self.namespace,),
            ))
        subject_list = list(dict.fromkeys(subjects))
        if not subject_list:
            return []
        if len(subject_list) <= 500:
            placeholders = ",".join("?" for _ in subject_list)
            return list(self._db.execute(
                _CURRENT_REVISIONS_SELECT
                + f" AND r.subject IN ({placeholders}) ORDER BY r.observed_at DESC, r.subject, r.key",
                [self.namespace, *subject_list],
            ))
        rows: list[sqlite3.Row] = []
        for i in range(0, len(subject_list), 500):
            chunk = subject_list[i:i + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows.extend(self._db.execute(
                _CURRENT_REVISIONS_SELECT + f" AND r.subject IN ({placeholders})",
                [self.namespace, *chunk],
            ))
        rows.sort(key=lambda r: (-r["observed_at"], r["subject"], r["key"]))
        return rows

    def _matching_lexical_identities(self, terms: list[str]) -> set[tuple[str, str]]:
        fts_terms = [t for t in terms if len(t) >= 3 and t.isascii()]
        if self._has_fts5 and fts_terms:
            match_expr = " ".join('"' + t.replace('"', '""') + '"' for t in fts_terms)
            rows_iter = self._db.execute(
                "SELECT r.subject, r.key, r.text "
                "FROM revisions_fts f "
                "JOIN revisions r ON r.rowid = f.rowid "
                "WHERE r.namespace=? AND revisions_fts MATCH ?",
                (self.namespace, match_expr),
            )
        else:
            rows_iter = self._db.execute(
                "SELECT subject, key, text FROM revisions WHERE namespace=?",
                (self.namespace,),
            )
        matched: set[tuple[str, str]] = set()
        for hrow in rows_iter:
            ident = (hrow["subject"], hrow["key"])
            if ident in matched:
                continue
            haystack = (hrow["subject"] + " " + hrow["key"] + " " + hrow["text"]).casefold()
            if all(t in haystack for t in terms):
                matched.add(ident)
        return matched

    def _record(self, row: sqlite3.Row) -> MemoryRecord:
        result: dict[str, Any] = dict(row)
        has_joined_ver = "_ver_verifier" in result
        ver_verifier = result.pop("_ver_verifier", None)
        ver_reason = result.pop("_ver_reason", None)
        ver_policy_reason = result.pop("_ver_policy_reason", None)
        ver_verified_at = result.pop("_ver_verified_at", None)
        result["evidence"] = json.loads(result["evidence"])
        if result["status"] == "verified":
            if has_joined_ver:
                if ver_verifier is not None:
                    result["verification"] = {
                        "verifier": ver_verifier,
                        "reason": ver_reason,
                        "policy_reason": ver_policy_reason,
                        "verified_at": ver_verified_at,
                    }
            else:
                ver = self._db.execute(
                    "SELECT verifier, reason, policy_reason, verified_at FROM verifications "
                    "WHERE namespace=? AND subject=? AND key=? AND revision=?",
                    (result["namespace"], result["subject"], result["key"], result["revision"]),
                ).fetchone()
                if ver is not None:
                    result["verification"] = dict(ver)
        return result  # type: ignore[return-value]

    def history(self, subject: str, key: str) -> list[MemoryRecord]:
        records = [self._record(r) for r in self._db.execute("""
            SELECT r.*,
                   v.verifier AS _ver_verifier,
                   v.reason AS _ver_reason,
                   v.policy_reason AS _ver_policy_reason,
                   v.verified_at AS _ver_verified_at
            FROM revisions r
            LEFT JOIN verifications v
              ON v.namespace = r.namespace
             AND v.subject = r.subject
             AND v.key = r.key
             AND v.revision = r.revision
            WHERE r.namespace=? AND r.subject=? AND r.key=?
            ORDER BY r.revision
        """, (self.namespace, subject, key))]
        for index, record in enumerate(records):
            record["superseded"] = index < len(records) - 1
        return records

    def _prepare_query_vector(self, query: str, mode: str) -> list[float] | None:
        if mode not in ("semantic", "hybrid"):
            return None
        if not callable(self.embedder):
            raise ValidationError("embedder callable required for semantic/hybrid retrieval")
        if mode == "semantic" and not query.strip():
            raise ValidationError("semantic retrieval requires a nonempty query")
        if not query.strip():
            return None
        if self._db.in_transaction:
            raise RuntimeError("embedder cannot be invoked inside an active transaction")
        return validate_vector(self.embedder(query))

    def _retrieve_in_tx(
        self,
        query: str,
        *,
        mode: str,
        weight: float,
        score_floor: float | None,
        query_vec: list[float] | None,
    ) -> tuple[list[MemoryRecord], int]:
        rows = self._current_rows()
        terms = query.casefold().split()
        if mode == "lexical" or not terms:
            if not terms:
                return [self._record(row) for row in rows], 0
            # Historical search terms lead to the *current* conclusion, never
            # to a superseded version presented as current knowledge.
            matched_idents = self._matching_lexical_identities(terms)
            return [
                self._record(row) for row in rows
                if (row["subject"], row["key"]) in matched_idents
            ], 0
        vectors: dict[tuple[str, str, int], list[float]] = {}
        for erow in self._db.execute(
            "SELECT subject, key, revision, vector FROM embeddings "
            "WHERE namespace=? AND model_name=?",
            (self.namespace, self.embedder_name),
        ):
            vectors[(erow["subject"], erow["key"], erow["revision"])] = json.loads(erow["vector"])
        matched_idents = self._matching_lexical_identities(terms) if mode == "hybrid" else set()
        uses_semantic = mode == "semantic" or (mode == "hybrid" and weight > 0.0)
        unindexed_records = 0
        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            ident = (row["subject"], row["key"], row["revision"])
            vec = vectors.get(ident)
            if vec is None and uses_semantic:
                unindexed_records += 1
            sem_score = cosine_similarity(query_vec, vec) if vec is not None else None
            if mode == "semantic":
                if sem_score is None:
                    continue
                if (sem_score >= score_floor if score_floor is not None else sem_score > 0.0):
                    scored.append((sem_score, row))
            else:
                lex_hit = (row["subject"], row["key"]) in matched_idents
                lex_score = 1.0 if lex_hit else 0.0
                sem_pos = max(0.0, sem_score) if sem_score is not None else 0.0
                combined = (1.0 - weight) * lex_score + weight * sem_pos
                if (combined >= score_floor if score_floor is not None else combined > 0.0):
                    scored.append((combined, row))
        scored.sort(key=lambda pair: (-pair[0], -pair[1]["observed_at"], pair[1]["subject"], pair[1]["key"]))
        return [self._record(row) for _, row in scored], unindexed_records

    def retrieve(
        self,
        query: str = "",
        *,
        mode: RetrievalMode = "lexical",
        semantic_weight: float = 0.5,
        min_score: float | None = None,
    ) -> list[MemoryRecord]:
        if not isinstance(query, str):
            raise ValidationError("query must be a string")
        mode_val, weight, score_floor = validate_retrieval_options(mode, semantic_weight, min_score)
        query_vec = self._prepare_query_vector(query, mode_val)
        # Reuse a caller's snapshot when inside a transaction, or own a read
        # snapshot so historical matching cannot see a newer revision.
        with self._tx(reuse=True):
            records, _ = self._retrieve_in_tx(
                query, mode=mode_val, weight=weight, score_floor=score_floor, query_vec=query_vec
            )
            return records

    @staticmethod
    def _artifact_matches_query(
        art: ArtifactRecord, terms: list[str], record_subjects: set[str]
    ) -> bool:
        if not terms:
            return True
        if art["subject"] is None or art["subject"] in record_subjects:
            return True
        haystack = (art["artifact_key"] + " " + (art["subject"] or "") + " " + art["text"]).casefold()
        return all(t in haystack for t in terms)

    def context(
        self,
        query: str = "",
        *,
        budget: int = 2000,
        include_artifacts: bool = True,
        mode: RetrievalMode = "lexical",
        semantic_weight: float = 0.5,
        min_score: float | None = None,
    ) -> ContextResult:
        if not isinstance(query, str):
            raise ValidationError("query must be a string")
        if type(include_artifacts) is not bool:
            raise ValidationError("include_artifacts must be a bool")
        mode_val, weight, score_floor = validate_retrieval_options(mode, semantic_weight, min_score)
        if self._db.in_transaction:
            raise RuntimeError("context cannot be called inside an active transaction")
        query_vec = self._prepare_query_vector(query, mode_val)
        with self._tx():
            checkpoint = self.checkpoint
            pending = self._db.execute(
                "SELECT COUNT(*) FROM sources WHERE namespace=? AND seq>?",
                (self.namespace, checkpoint),
            ).fetchone()[0]
            latest = self._db.execute(
                "SELECT MAX(observed_at) FROM sources WHERE namespace=?",
                (self.namespace,),
            ).fetchone()[0]
            latest_consumed = self._db.execute(
                "SELECT MAX(observed_at) FROM sources WHERE namespace=? AND seq<=?",
                (self.namespace, checkpoint),
            ).fetchone()[0]
            records, unindexed_records = self._retrieve_in_tx(
                query, mode=mode_val, weight=weight, score_floor=score_floor, query_vec=query_vec
            )
            all_artifacts = self.artifacts(include_stale=True) if include_artifacts else []
        stale_count = 0
        fresh_artifacts: list[ArtifactRecord] = []
        if include_artifacts:
            terms = query.casefold().split()
            record_subjects = {r["subject"] for r in records}
            for art in all_artifacts:
                if not self._artifact_matches_query(art, terms, record_subjects):
                    continue
                if art["stale"]:
                    stale_count += 1
                else:
                    fresh_artifacts.append(art)
        metadata = dict(
            namespace=self.namespace,
            checkpoint=checkpoint,
            pending=pending,
            latest_source_observed_at=latest,
            counter=self.counter_name,
            latest_consumed_source_observed_at=latest_consumed,
            derived_artifacts=[],
        )
        return render(
            records, metadata, budget, self.token_counter,
            artifacts=fresh_artifacts, stale_artifacts=stale_count,
            unindexed_records=unindexed_records,
        )

    def embedding_status(self) -> EmbeddingStatus:
        with self._tx(reuse=True):
            current_rows = list(self._db.execute("""
                SELECT r.subject, r.key, r.revision FROM revisions r
                WHERE r.namespace=? AND r.revision=(
                    SELECT MAX(v.revision) FROM revisions v
                    WHERE v.namespace=r.namespace AND v.subject=r.subject AND v.key=r.key)
            """, (self.namespace,)))
            indexed_keys = {
                (r["subject"], r["key"], r["revision"])
                for r in self._db.execute(
                    "SELECT subject, key, revision FROM embeddings WHERE namespace=? AND model_name=?",
                    (self.namespace, self.embedder_name),
                )
            }
            indexed_current = sum(
                1 for r in current_rows
                if (r["subject"], r["key"], r["revision"]) in indexed_keys
            )
            other_models = [
                r[0] for r in self._db.execute(
                    "SELECT DISTINCT model_name FROM embeddings "
                    "WHERE namespace=? AND model_name<>? ORDER BY model_name",
                    (self.namespace, self.embedder_name),
                )
            ]
            return dict(
                namespace=self.namespace,
                model_name=self.embedder_name,
                current_records=len(current_rows),
                indexed_current=indexed_current,
                pending_current=len(current_rows) - indexed_current,
                other_models=other_models,
            )  # type: ignore[return-value]

    def _compute_pending_embeddings(
        self, max_records: int | None
    ) -> tuple[list[tuple[MemoryRecord, list[float]]], int | None]:
        with self._tx():
            current_rows = self._current_rows()
            indexed = {
                (r["subject"], r["key"], r["revision"])
                for r in self._db.execute(
                    "SELECT subject, key, revision FROM embeddings WHERE namespace=? AND model_name=?",
                    (self.namespace, self.embedder_name),
                )
            }
            dim_row = self._db.execute(
                "SELECT dimensions FROM embeddings WHERE namespace=? AND model_name=? LIMIT 1",
                (self.namespace, self.embedder_name),
            ).fetchone()
            expected_dim = dim_row["dimensions"] if dim_row else None
            pending = [
                self._record(r) for r in current_rows
                if (r["subject"], r["key"], r["revision"]) not in indexed
            ]
            if max_records is not None:
                pending = pending[:max_records]
        computed: list[tuple[MemoryRecord, list[float]]] = []
        assert self.embedder is not None
        for rec in pending:
            vec = validate_vector(self.embedder(embedding_text(rec)))
            if expected_dim is None:
                expected_dim = len(vec)
            elif len(vec) != expected_dim:
                raise ValidationError(
                    f"embedding dimension mismatch for model '{self.embedder_name}': "
                    f"expected {expected_dim}, got {len(vec)}"
                )
            computed.append((rec, vec))
        return computed, expected_dim

    def _upsert_embeddings_in_tx(
        self,
        computed: list[tuple[MemoryRecord, list[float]]],
        expected_dim: int | None,
    ) -> int:
        if expected_dim is not None:
            dim_row = self._db.execute(
                "SELECT dimensions FROM embeddings WHERE namespace=? AND model_name=? LIMIT 1",
                (self.namespace, self.embedder_name),
            ).fetchone()
            if dim_row is not None and dim_row["dimensions"] != expected_dim:
                raise ValidationError(
                    f"embedding dimension mismatch for model '{self.embedder_name}': "
                    f"stored {dim_row['dimensions']}, got {expected_dim}"
                )
        inserted = 0
        for rec, vec in computed:
            current_row = self._db.execute(
                "SELECT revision, kind, status, text, observed_at, evidence "
                "FROM revisions WHERE namespace=? AND subject=? AND key=? "
                "ORDER BY revision DESC LIMIT 1",
                (self.namespace, rec["subject"], rec["key"]),
            ).fetchone()
            if (
                current_row is None
                or current_row["revision"] != rec["revision"]
                or current_row["kind"] != rec["kind"]
                or current_row["status"] != rec["status"]
                or current_row["text"] != rec["text"]
                or current_row["observed_at"] != rec["observed_at"]
                or json.loads(current_row["evidence"]) != rec["evidence"]
            ):
                continue
            cur = self._db.execute(
                "INSERT OR IGNORE INTO embeddings VALUES (?,?,?,?,?,?,?)",
                (
                    self.namespace,
                    rec["subject"],
                    rec["key"],
                    rec["revision"],
                    self.embedder_name,
                    len(vec),
                    json.dumps(vec),
                ),
            )
            inserted += cur.rowcount
        return inserted

    def index_embeddings(self, *, max_records: int = 64) -> int:
        if type(max_records) is not int or max_records < 1:
            raise ValidationError("max_records must be an integer >= 1")
        if not callable(self.embedder):
            raise ValidationError("embedder callable required to index embeddings")
        computed, expected_dim = self._compute_pending_embeddings(max_records)
        if not computed:
            return 0
        with self._tx(immediate=True):
            return self._upsert_embeddings_in_tx(computed, expected_dim)

    def reindex_embeddings(self, *, drop_old_models: bool = True) -> ReindexReport:
        if not isinstance(drop_old_models, bool):
            raise ValidationError("drop_old_models must be a bool")
        if not callable(self.embedder):
            raise ValidationError("embedder callable required to reindex embeddings")
        computed, expected_dim = self._compute_pending_embeddings(None)
        with self._tx(immediate=True):
            indexed = self._upsert_embeddings_in_tx(computed, expected_dim)
            pruned_superseded = self._db.execute("""
                DELETE FROM embeddings WHERE namespace=? AND model_name=? AND NOT EXISTS (
                    SELECT 1 FROM revisions r
                    WHERE r.namespace=embeddings.namespace AND r.subject=embeddings.subject
                      AND r.key=embeddings.key AND r.revision=embeddings.revision
                      AND r.revision=(
                          SELECT MAX(v.revision) FROM revisions v
                          WHERE v.namespace=r.namespace AND v.subject=r.subject AND v.key=r.key
                      )
                )
            """, (self.namespace, self.embedder_name)).rowcount
            dropped_old_models = 0
            if drop_old_models:
                dropped_old_models = self._db.execute(
                    "DELETE FROM embeddings WHERE namespace=? AND model_name<>?",
                    (self.namespace, self.embedder_name),
                ).rowcount
            return dict(
                namespace=self.namespace,
                model_name=self.embedder_name,
                indexed=indexed,
                pruned_superseded=pruned_superseded,
                dropped_old_models=dropped_old_models,
            )  # type: ignore[return-value]

    @staticmethod
    def _artifact_record(row: sqlite3.Row) -> ArtifactRecord:
        result: dict[str, Any] = dict(row)
        result["dependencies"] = json.loads(result["dependencies"])
        result["stale"] = bool(result["stale"])
        return result  # type: ignore[return-value]

    def _invalidate_artifacts(self, *, subject: str, key: str | None = None, reason: str) -> int:
        rows = list(self._db.execute(
            "SELECT kind, artifact_key, subject, dependencies FROM derived_artifacts "
            "WHERE namespace=? AND stale=0",
            (self.namespace,),
        ))
        invalidated = 0
        for row in rows:
            deps = json.loads(row["dependencies"])
            dep_match = any(
                d["subject"] == subject and (key is None or d["key"] == key)
                for d in deps
            )
            scope_match = row["subject"] is None or row["subject"] == subject
            if dep_match or scope_match:
                self._db.execute(
                    "UPDATE derived_artifacts SET stale=1, invalidated_reason=? "
                    "WHERE namespace=? AND kind=? AND artifact_key=?",
                    (reason, self.namespace, row["kind"], row["artifact_key"]),
                )
                invalidated += 1
        return invalidated

    def artifacts(self, *, subject: str | None = None, include_stale: bool = False) -> list[ArtifactRecord]:
        clauses = ["namespace=?"]
        params: list[Any] = [self.namespace]
        if subject is not None:
            clauses.append("subject=?")
            params.append(subject)
        if not include_stale:
            clauses.append("stale=0")
        sql = (
            "SELECT * FROM derived_artifacts WHERE " + " AND ".join(clauses)
            + " ORDER BY observed_at DESC, kind, artifact_key"
        )
        return [self._artifact_record(r) for r in self._db.execute(sql, params)]

    def summarize(
        self,
        subject: str | None = None,
        *,
        key: str | None = None,
        kind: ArtifactKind | None = None,
        max_records: int = 32,
        max_chars: int = 64000,
    ) -> ArtifactRecord:
        kind_val, artifact_key = validate_summary_params(subject, key, kind, max_records, max_chars)
        if not callable(self.summarizer):
            raise ValidationError("summarizer callable required to build derived artifacts")
        with self._tx():
            checkpoint, generation = self._db.execute(
                "SELECT checkpoint,generation FROM scopes WHERE namespace=?",
                (self.namespace,),
            ).fetchone()
            matching = [
                self._record(r)
                for r in self._current_rows(subjects=[subject] if subject is not None else None)
            ]
        if not matching:
            raise ValidationError("no current records available to summarize")
        request = dict(
            namespace=self.namespace,
            kind=kind_val,
            artifact_key=artifact_key,
            subject=subject,
            records=matching[:max_records],
            records_omitted=max(0, len(matching) - max_records),
            checkpoint=checkpoint,
            generation=generation,
        )
        if len(json.dumps(request, ensure_ascii=False)) > max_chars:
            raise BudgetExceededError("summary snapshot exceeds max_chars; reduce max_records or raise explicit limit")
        answer = self.summarizer(copy.deepcopy(request))
        parsed = validate_summary_response(answer, request["records"])
        with self._tx(immediate=True):
            state = self._db.execute(
                "SELECT checkpoint,generation FROM scopes WHERE namespace=?",
                (self.namespace,),
            ).fetchone()
            if tuple(state) != (checkpoint, generation):
                raise SnapshotConflictError("snapshot conflict; retry from fresh state")
            existing = self._db.execute(
                "SELECT version, subject FROM derived_artifacts WHERE namespace=? AND kind=? AND artifact_key=?",
                (self.namespace, kind_val, artifact_key),
            ).fetchone()
            if existing is not None and existing["subject"] != subject:
                raise ValidationError(
                    f"artifact key '{artifact_key}' already belongs to a different subject scope"
                )
            version = (existing["version"] + 1) if existing else 1
            self._db.execute(
                """
                INSERT INTO derived_artifacts (
                    namespace, kind, artifact_key, subject, version, text, dependencies,
                    source_checkpoint, source_generation, observed_at, stale, invalidated_reason
                ) VALUES (?,?,?,?,?,?,?,?,?,?,0,NULL)
                ON CONFLICT(namespace, kind, artifact_key) DO UPDATE SET
                    subject=excluded.subject,
                    version=excluded.version,
                    text=excluded.text,
                    dependencies=excluded.dependencies,
                    source_checkpoint=excluded.source_checkpoint,
                    source_generation=excluded.source_generation,
                    observed_at=excluded.observed_at,
                    stale=0,
                    invalidated_reason=NULL
                """,
                (
                    self.namespace,
                    kind_val,
                    artifact_key,
                    subject,
                    version,
                    parsed["text"],
                    json.dumps(parsed["dependencies"]),
                    checkpoint,
                    generation,
                    parsed["observed_at"],
                ),
            )
            row = self._db.execute(
                "SELECT * FROM derived_artifacts WHERE namespace=? AND kind=? AND artifact_key=?",
                (self.namespace, kind_val, artifact_key),
            ).fetchone()
            return self._artifact_record(row)

    def sources(self) -> list[SourceRecord]:
        return [dict(r) for r in self._db.execute(
            "SELECT * FROM sources WHERE namespace=? ORDER BY seq", (self.namespace,)
        )]  # type: ignore[return-value]

    def erase_subject(self, subject: str) -> EraseSubjectReport:
        if not isinstance(subject, str) or not subject.strip():
            raise ValidationError("subject must be a nonempty string")
        with self._tx(immediate=True):
            deleted_verifications = self._db.execute(
                "DELETE FROM verifications WHERE namespace=? AND subject=?",
                (self.namespace, subject),
            ).rowcount
            deleted_revisions = self._db.execute(
                "DELETE FROM revisions WHERE namespace=? AND subject=?",
                (self.namespace, subject),
            ).rowcount
            deleted_sources = self._db.execute(
                "DELETE FROM sources WHERE namespace=? AND subject=?",
                (self.namespace, subject),
            ).rowcount
            deleted_artifacts = self._db.execute(
                "DELETE FROM derived_artifacts WHERE namespace=? AND subject=?",
                (self.namespace, subject),
            ).rowcount
            deleted_embeddings = self._db.execute(
                "DELETE FROM embeddings WHERE namespace=? AND subject=?",
                (self.namespace, subject),
            ).rowcount
            invalidated_artifacts = self._invalidate_artifacts(
                subject=subject,
                key=None,
                reason=f"subject_erased:{subject}",
            )
            self._db.execute(
                "UPDATE scopes SET generation=generation+1 WHERE namespace=?",
                (self.namespace,),
            )
            return dict(
                namespace=self.namespace,
                subject=subject,
                deleted_sources=deleted_sources,
                deleted_revisions=deleted_revisions,
                deleted_verifications=deleted_verifications,
                deleted_artifacts=deleted_artifacts,
                invalidated_artifacts=invalidated_artifacts,
                deleted_embeddings=deleted_embeddings,
            )  # type: ignore[return-value]

    def erase_namespace(self) -> EraseNamespaceReport:
        with self._tx(immediate=True):
            deleted_verifications = self._db.execute(
                "DELETE FROM verifications WHERE namespace=?", (self.namespace,)
            ).rowcount
            deleted_revisions = self._db.execute(
                "DELETE FROM revisions WHERE namespace=?", (self.namespace,)
            ).rowcount
            deleted_sources = self._db.execute(
                "DELETE FROM sources WHERE namespace=?", (self.namespace,)
            ).rowcount
            deleted_artifacts = self._db.execute(
                "DELETE FROM derived_artifacts WHERE namespace=?", (self.namespace,)
            ).rowcount
            deleted_embeddings = self._db.execute(
                "DELETE FROM embeddings WHERE namespace=?", (self.namespace,)
            ).rowcount
            self._db.execute(
                "UPDATE scopes SET checkpoint=0, generation=generation+1 WHERE namespace=?",
                (self.namespace,),
            )
            return dict(
                namespace=self.namespace,
                deleted_sources=deleted_sources,
                deleted_revisions=deleted_revisions,
                deleted_verifications=deleted_verifications,
                deleted_artifacts=deleted_artifacts,
                deleted_embeddings=deleted_embeddings,
            )  # type: ignore[return-value]

    def prune_sources(self, *, before_observed_at: int | float, keep_referenced: bool = True) -> PruneReport:
        cutoff = _validate_timestamp(before_observed_at, "before_observed_at")
        if not isinstance(keep_referenced, bool):
            raise ValidationError("keep_referenced must be a bool")
        with self._tx(immediate=True):
            checkpoint = self.checkpoint
            candidates = list(self._db.execute(
                "SELECT seq, source_id FROM sources WHERE namespace=? AND observed_at<? ORDER BY seq",
                (self.namespace, cutoff),
            ))
            referenced: set[str] = set()
            if keep_referenced:
                for row in self._db.execute(
                    "SELECT evidence FROM revisions WHERE namespace=?", (self.namespace,)
                ):
                    for item in json.loads(row["evidence"]):
                        referenced.add(item["source_id"])
            to_delete: list[int] = []
            skipped_pending = 0
            skipped_referenced = 0
            for row in candidates:
                if row["seq"] > checkpoint:
                    skipped_pending += 1
                elif keep_referenced and row["source_id"] in referenced:
                    skipped_referenced += 1
                else:
                    to_delete.append(row["seq"])
            for seq in to_delete:
                self._db.execute(
                    "DELETE FROM sources WHERE namespace=? AND seq=?",
                    (self.namespace, seq),
                )
            if to_delete:
                self._db.execute(
                    "UPDATE scopes SET generation=generation+1 WHERE namespace=?",
                    (self.namespace,),
                )
            return dict(
                namespace=self.namespace,
                before_observed_at=cutoff,
                deleted_sources=len(to_delete),
                skipped_referenced=skipped_referenced,
                skipped_pending=skipped_pending,
            )  # type: ignore[return-value]

    def vacuum(self) -> None:
        if self._db.in_transaction:
            raise RuntimeError("cannot vacuum inside an active transaction")
        self._db.execute("VACUUM")
        if self._has_fts5:
            with self._tx(immediate=True):
                rebuild_revisions_fts(self._db)
