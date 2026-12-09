"""TDD tests for zero-dependency AsyncMemory wrapper."""
import asyncio
import pytest

import citemem
from test_embeddings import fixture_embedder_v1
from test_memory import change, response


def test_async_memory_end_to_end_with_async_and_sync_callbacks(tmp_path):
    assert "AsyncMemory" in citemem.__all__
    from citemem import AsyncMemory, ValidationError, VerificationRejectedError

    async def run():
        path = tmp_path / "async.db"

        async def async_completion(req):
            await asyncio.sleep(0.005)
            return response(req, [
                change("s1", "Server: OldHTTP/1.0", kind="fact", status="asserted", text="Server: OldHTTP/1.0")
            ])

        async def async_policy(req):
            await asyncio.sleep(0.005)
            if req["verifier"] == "lead":
                return {"approved": True, "reason": "async verified"}
            return {"approved": False, "reason": "unauthorized"}

        async def async_summarizer(req):
            await asyncio.sleep(0.005)
            return {
                "complete": True,
                "text": "Async profile: " + req["records"][0]["text"],
                "based_on": [
                    {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
                    for r in req["records"]
                ],
            }

        async def async_embedder(text):
            await asyncio.sleep(0.001)
            return fixture_embedder_v1(text)

        mem = AsyncMemory(
            path, "tenant:async",
            completion=async_completion,
            token_counter=len,
            verification_policy=async_policy,
            summarizer=async_summarizer,
            embedder=async_embedder,
            embedder_name="async-v1",
            wal=True,
        )
        # Calling before opening fails closed
        with pytest.raises(RuntimeError, match="not open"):
            await mem.sources()

        async with mem:
            assert await mem.schema_version() == citemem.SCHEMA_VERSION
            assert await mem.ingest("s1", "Server: OldHTTP/1.0", subject="host", origin="tool", observed_at=10) is True
            assert await mem.process_pending() == 1
            assert await mem.checkpoint() == 1

            # Policy rejection propagates typed VerificationRejectedError
            with pytest.raises(VerificationRejectedError):
                await mem.verify(
                    "host", "service", expected_revision=1,
                    evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}],
                    verifier="guest",
                )

            verified = await mem.verify(
                "host", "service", expected_revision=1,
                evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}],
                verifier="lead",
            )
            assert verified["status"] == "verified"

            art = await mem.summarize(subject="host")
            assert art["version"] == 1
            assert len(await mem.artifacts()) == 1

            assert await mem.index_embeddings() == 1
            assert (await mem.embedding_status())["pending_current"] == 0

            # Concurrent gather calls safely serialize on dedicated SQLite worker thread
            hits, hist, ctx, srcs = await asyncio.gather(
                mem.retrieve("OldHTTP"),
                mem.history("host", "service"),
                mem.context("OldHTTP", budget=3000),
                mem.sources(),
            )
            assert len(hits) == 1 and hits[0]["status"] == "verified"
            assert len(hist) == 2
            assert ctx["degraded"] is False
            assert len(srcs) == 1

            # ValidationError propagates cleanly
            with pytest.raises(ValidationError):
                await mem.ingest("s1", "TAMPERED", subject="host", origin="tool", observed_at=10)

            erased = await mem.erase_subject("host")
            assert erased["deleted_revisions"] == 2
            await mem.vacuum()

        # Calling after closing fails closed
        with pytest.raises(RuntimeError, match="not open"):
            await mem.retrieve()

    asyncio.run(run())
