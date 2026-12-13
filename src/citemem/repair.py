"""Zero-dependency completion repair wrappers and stale-artifact refresh helpers.

These opt-in helpers preserve all citemem epistemic and transactional invariants:
- `with_repair` / `with_async_repair` validate candidate completion outputs against
  `citemem.validation.validate_response` outside any SQLite transaction and give the
  host-provided repair callback a bounded number of retries with the exact
  `ValidationError` reason. Quotes are never forged or weakened.
- `refresh_stale_artifacts` / `refresh_stale_artifacts_async` rebuild all currently
  `stale=True` derived artifacts through `Memory.summarize` / `AsyncMemory.summarize`.
"""
from __future__ import annotations

import copy
import inspect
from typing import Any, Awaitable, Callable

from .exceptions import ValidationError
from .types import ArtifactRecord, CompletionFn, CompletionRequest, CompletionResponse
from .validation import validate_response

RepairFn = Callable[[CompletionRequest, Any, str], CompletionResponse]
AsyncCompletionFn = Callable[[CompletionRequest], Awaitable[CompletionResponse]]
AsyncRepairFn = Callable[[CompletionRequest, Any, str], Awaitable[CompletionResponse]]
RetryHookFn = Callable[[int, str], None]


def _validate_repair_args(
    completion: Any,
    repair: Any,
    max_retries: int,
    on_retry: Any,
) -> None:
    if not callable(completion):
        raise ValidationError("completion must be callable")
    if not callable(repair):
        raise ValidationError("repair must be callable")
    if type(max_retries) is not int or max_retries < 0:
        raise ValidationError("max_retries must be an integer >= 0")
    if on_retry is not None and not callable(on_retry):
        raise ValidationError("on_retry must be callable or None")


def with_repair(
    completion: CompletionFn,
    repair: RepairFn,
    *,
    max_retries: int = 1,
    on_retry: RetryHookFn | None = None,
) -> CompletionFn:
    """Wrap a synchronous completion callable with bounded validation-guided self-repair.

    On `ValidationError` (or malformed JSON/value errors), calls
    `repair(request_copy, invalid_answer, error_message)` up to `max_retries` times.
    If the final attempt still fails validation, the last `ValidationError` is raised
    (or returned for `Memory.process_pending` to fail closed without advancing checkpoint).
    """
    _validate_repair_args(completion, repair, max_retries, on_retry)

    def wrapped(request: CompletionRequest) -> CompletionResponse:
        answer: Any = None
        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                if attempt == 0:
                    answer = completion(copy.deepcopy(request))
                else:
                    assert last_exc is not None
                    if on_retry is not None:
                        on_retry(attempt, str(last_exc))
                    answer = repair(copy.deepcopy(request), copy.deepcopy(answer), str(last_exc))
                validate_response(answer, request["new_sources"], request["overlap"])
                return answer
            except (ValidationError, ValueError, TypeError, KeyError) as exc:
                last_exc = exc
                if attempt >= max_retries:
                    if isinstance(exc, ValidationError):
                        raise
                    raise ValidationError(str(exc)) from exc
        assert last_exc is not None
        raise ValidationError(str(last_exc)) from last_exc

    return wrapped


def with_async_repair(
    completion: Callable[[CompletionRequest], Any],
    repair: Callable[[CompletionRequest, Any, str], Any],
    *,
    max_retries: int = 1,
    on_retry: Callable[[int, str], Any] | None = None,
) -> AsyncCompletionFn:
    """Async counterpart to `with_repair` for `AsyncMemory`."""
    _validate_repair_args(completion, repair, max_retries, on_retry)

    async def _maybe_await(value: Any) -> Any:
        if inspect.isawaitable(value):
            return await value
        return value

    async def wrapped(request: CompletionRequest) -> CompletionResponse:
        answer: Any = None
        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                if attempt == 0:
                    answer = await _maybe_await(completion(copy.deepcopy(request)))
                else:
                    assert last_exc is not None
                    if on_retry is not None:
                        await _maybe_await(on_retry(attempt, str(last_exc)))
                    answer = await _maybe_await(
                        repair(copy.deepcopy(request), copy.deepcopy(answer), str(last_exc))
                    )
                validate_response(answer, request["new_sources"], request["overlap"])
                return answer
            except (ValidationError, ValueError, TypeError, KeyError) as exc:
                last_exc = exc
                if attempt >= max_retries:
                    if isinstance(exc, ValidationError):
                        raise
                    raise ValidationError(str(exc)) from exc
        assert last_exc is not None
        raise ValidationError(str(last_exc)) from last_exc

    return wrapped


def refresh_stale_artifacts(
    memory: Any,
    *,
    subject: str | None = None,
    max_records: int = 64,
    max_chars: int = 64000,
) -> list[ArtifactRecord]:
    """Rebuild all currently `stale=True` derived artifacts in `memory`.

    Preserves each stale artifact's `kind`, `subject`, and `artifact_key`.
    Returns the list of refreshed `ArtifactRecord` objects.
    """
    stale = [
        art for art in memory.artifacts(subject=subject, include_stale=True)
        if art["stale"]
    ]
    refreshed: list[ArtifactRecord] = []
    for art in stale:
        updated = memory.summarize(
            kind=art["kind"],
            subject=art["subject"],
            key=art["artifact_key"],
            max_records=max_records,
            max_chars=max_chars,
        )
        refreshed.append(updated)
    return refreshed


async def refresh_stale_artifacts_async(
    memory: Any,
    *,
    subject: str | None = None,
    max_records: int = 64,
    max_chars: int = 64000,
) -> list[ArtifactRecord]:
    """Async counterpart to `refresh_stale_artifacts` for `AsyncMemory`."""
    stale = [
        art for art in await memory.artifacts(subject=subject, include_stale=True)
        if art["stale"]
    ]
    refreshed: list[ArtifactRecord] = []
    for art in stale:
        updated = await memory.summarize(
            kind=art["kind"],
            subject=art["subject"],
            key=art["artifact_key"],
            max_records=max_records,
            max_chars=max_chars,
        )
        refreshed.append(updated)
    return refreshed
