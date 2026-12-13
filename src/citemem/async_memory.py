"""Zero-dependency asyncio wrapper around citemem.Memory.

SQLite connections are thread-bound; AsyncMemory owns a dedicated single-thread
executor created explicitly on `await mem.open()` / `async with AsyncMemory(...)`
so all SQLite operations safely serialize on one thread without blocking the
caller's event loop. Injected callbacks (`completion`, `verification_policy`,
`summarizer`, `embedder`) may be either regular synchronous callables or
`async def` coroutines — async callbacks are dispatched back onto the caller's
running event loop while no SQLite transaction is open.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import inspect
import os
from typing import Any, Callable

from .memory import Memory
from .types import (
    ArtifactKind,
    ArtifactRecord,
    ChangeInput,
    ContextResult,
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
    TokenCounterFn,
)


def _bridge_callback(fn: Callable[..., Any] | None, loop: asyncio.AbstractEventLoop) -> Callable[..., Any] | None:
    if fn is None or not callable(fn):
        return fn
    if not inspect.iscoroutinefunction(fn):
        # Also support callable objects returning a coroutine at call time.
        def sync_or_async_wrapper(*args: Any, **kwargs: Any) -> Any:
            result = fn(*args, **kwargs)
            if inspect.isawaitable(result):
                return asyncio.run_coroutine_threadsafe(result, loop).result()
            return result

        return sync_or_async_wrapper

    def async_wrapper(*args: Any, **kwargs: Any) -> Any:
        coro = fn(*args, **kwargs)
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    return async_wrapper


class AsyncMemory:
    """Asyncio-friendly wrapper around `citemem.Memory`."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        namespace: str,
        *,
        completion: Callable[..., Any] | None = None,
        token_counter: TokenCounterFn,
        counter_name: str = "unverified injected counter",
        verification_policy: Callable[..., Any] | None = None,
        summarizer: Callable[..., Any] | None = None,
        embedder: Callable[..., Any] | None = None,
        embedder_name: str = "unverified injected embedder",
        busy_timeout_ms: int = 5000,
        wal: bool = False,
    ) -> None:
        self._init_args = (path, namespace)
        self._init_kwargs: dict[str, Any] = dict(
            completion=completion,
            token_counter=token_counter,
            counter_name=counter_name,
            verification_policy=verification_policy,
            summarizer=summarizer,
            embedder=embedder,
            embedder_name=embedder_name,
            busy_timeout_ms=busy_timeout_ms,
            wal=wal,
        )
        self.namespace = namespace
        self._executor: ThreadPoolExecutor | None = None
        self._memory: Memory | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    async def open(self) -> AsyncMemory:
        if self._memory is not None:
            return self
        loop = asyncio.get_running_loop()
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="citemem-async")
        kwargs = dict(self._init_kwargs)
        for key in ("completion", "verification_policy", "summarizer", "embedder"):
            kwargs[key] = _bridge_callback(kwargs[key], loop)
        try:
            mem = await loop.run_in_executor(executor, partial(Memory, *self._init_args, **kwargs))
        except BaseException:
            executor.shutdown(wait=True)
            raise
        self._loop = loop
        self._executor = executor
        self._memory = mem
        return self

    async def aclose(self) -> None:
        mem = self._memory
        executor = self._executor
        self._memory = None
        self._executor = None
        self._loop = None
        if mem is not None and executor is not None:
            loop = asyncio.get_running_loop()
            try:
                await loop.run_in_executor(executor, mem.close)
            finally:
                executor.shutdown(wait=True)
        elif executor is not None:
            executor.shutdown(wait=True)

    async def __aenter__(self) -> AsyncMemory:
        return await self.open()

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    def _require_open(self) -> tuple[Memory, ThreadPoolExecutor]:
        if self._memory is None or self._executor is None:
            raise RuntimeError("AsyncMemory is not open; use 'async with AsyncMemory(...)' or call 'await open()'")
        return self._memory, self._executor

    async def _run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        _, executor = self._require_open()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(executor, partial(fn, *args, **kwargs))

    async def schema_version(self) -> int:
        mem, _ = self._require_open()
        return await self._run(lambda: mem.schema_version)

    async def fts5_enabled(self) -> bool:
        mem, _ = self._require_open()
        return await self._run(lambda: mem.fts5_enabled)

    async def checkpoint(self) -> int:
        mem, _ = self._require_open()
        return await self._run(lambda: mem.checkpoint)

    async def ingest(
        self,
        source_id: str,
        text: str,
        *,
        subject: str,
        origin: Origin,
        observed_at: int | float,
    ) -> bool:
        mem, _ = self._require_open()
        return await self._run(
            mem.ingest, source_id, text, subject=subject, origin=origin, observed_at=observed_at
        )

    async def process_pending(
        self,
        *,
        max_sources: int = 32,
        overlap: int = 4,
        max_current: int = 32,
        max_chars: int = 64000,
    ) -> int:
        mem, _ = self._require_open()
        return await self._run(
            mem.process_pending,
            max_sources=max_sources,
            overlap=overlap,
            max_current=max_current,
            max_chars=max_chars,
        )

    async def revise(self, change: ChangeInput) -> MemoryRecord:
        mem, _ = self._require_open()
        return await self._run(mem.revise, change)

    async def verify(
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
        mem, _ = self._require_open()
        return await self._run(
            mem.verify,
            subject,
            key,
            expected_revision=expected_revision,
            evidence=evidence,
            verifier=verifier,
            reason=reason,
            verified_at=verified_at,
        )

    async def retrieve(
        self,
        query: str = "",
        *,
        mode: RetrievalMode = "lexical",
        semantic_weight: float = 0.5,
        min_score: float | None = None,
    ) -> list[MemoryRecord]:
        mem, _ = self._require_open()
        return await self._run(
            mem.retrieve,
            query,
            mode=mode,
            semantic_weight=semantic_weight,
            min_score=min_score,
        )

    async def history(self, subject: str, key: str) -> list[MemoryRecord]:
        mem, _ = self._require_open()
        return await self._run(mem.history, subject, key)

    async def context(
        self,
        query: str = "",
        *,
        budget: int = 2000,
        include_artifacts: bool = True,
        mode: RetrievalMode = "lexical",
        semantic_weight: float = 0.5,
        min_score: float | None = None,
    ) -> ContextResult:
        mem, _ = self._require_open()
        return await self._run(
            mem.context,
            query,
            budget=budget,
            include_artifacts=include_artifacts,
            mode=mode,
            semantic_weight=semantic_weight,
            min_score=min_score,
        )

    async def summarize(
        self,
        subject: str | None = None,
        *,
        key: str | None = None,
        kind: ArtifactKind | None = None,
        max_records: int = 32,
        max_chars: int = 64000,
    ) -> ArtifactRecord:
        mem, _ = self._require_open()
        return await self._run(
            mem.summarize,
            subject,
            key=key,
            kind=kind,
            max_records=max_records,
            max_chars=max_chars,
        )

    async def artifacts(
        self, *, subject: str | None = None, include_stale: bool = False
    ) -> list[ArtifactRecord]:
        mem, _ = self._require_open()
        return await self._run(mem.artifacts, subject=subject, include_stale=include_stale)

    async def index_embeddings(self, *, max_records: int = 64) -> int:
        mem, _ = self._require_open()
        return await self._run(mem.index_embeddings, max_records=max_records)

    async def reindex_embeddings(self, *, drop_old_models: bool = True) -> ReindexReport:
        mem, _ = self._require_open()
        return await self._run(mem.reindex_embeddings, drop_old_models=drop_old_models)

    async def embedding_status(self) -> EmbeddingStatus:
        mem, _ = self._require_open()
        return await self._run(mem.embedding_status)

    async def sources(self) -> list[SourceRecord]:
        mem, _ = self._require_open()
        return await self._run(mem.sources)

    async def prune_sources(
        self, *, before_observed_at: int | float, keep_referenced: bool = True
    ) -> PruneReport:
        mem, _ = self._require_open()
        return await self._run(
            mem.prune_sources,
            before_observed_at=before_observed_at,
            keep_referenced=keep_referenced,
        )

    async def erase_subject(self, subject: str) -> EraseSubjectReport:
        mem, _ = self._require_open()
        return await self._run(mem.erase_subject, subject)

    async def erase_namespace(self) -> EraseNamespaceReport:
        mem, _ = self._require_open()
        return await self._run(mem.erase_namespace)

    async def vacuum(self) -> None:
        mem, _ = self._require_open()
        await self._run(mem.vacuum)
