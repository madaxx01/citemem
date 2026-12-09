"""Review regressions: real SQLite, deterministic completion boundary only."""
import pytest

from citemem import Memory
from test_memory import change, response


def refuted_memory(m, kind="hypothesis"):
    m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
    m.revise(change(kind=kind, status="asserted" if kind == "fact" else "tentative",
                    text="Server: OldHTTP"))
    m.ingest("s2", "patched", subject="host", origin="tool", observed_at=20)
    m.revise(change("s2", "patched", kind=kind, status="refuted", text="patched", expected_revision=1))
    m.completion = lambda req: response(req, [])
    m.process_pending()


def test_asserted_timestamp_comes_from_matching_quote(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        m.ingest("s2", "unrelated", subject="host", origin="tool", observed_at=30)
        item = change(kind="fact", status="asserted", text="Server: OldHTTP",
                      evidence=[dict(source_id="s1", quote="Server: OldHTTP"),
                                dict(source_id="s2", quote="unrelated")])
        m.completion = lambda req: response(req, [item])
        assert m.process_pending() == 2
        assert m.retrieve()[0]["observed_at"] == 10


@pytest.mark.parametrize("kind,path", [("fact", "explicit"), ("hypothesis", "explicit"),
                                        ("hypothesis", "extraction")])
def test_old_evidence_cannot_borrow_unrelated_new_source_age(tmp_path, kind, path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        refuted_memory(m, kind)
        m.ingest("s3", "port open", subject="host", origin="tool", observed_at=30)
        stale = change(kind=kind, status="asserted" if kind == "fact" else "tentative",
                       text="Server: OldHTTP", expected_revision=2,
                       evidence=[dict(source_id="s1", quote="Server: OldHTTP"),
                                 dict(source_id="s3", quote="port open")])
        m.completion = lambda req: response(req, [stale])
        with pytest.raises(ValueError, match="stale"):
            m.revise(stale) if path == "explicit" else m.process_pending()
        assert m.checkpoint == 2
        assert len(m.history("host", "service")) == 2
        assert m.retrieve()[0]["status"] == "refuted"
        # Genuine new direct observations remain valid corrections.
        m.ingest("s4", "Server: NewHTTP", subject="host", origin="tool", observed_at=40)
        correction = change("s4", "Server: NewHTTP", kind=kind,
                            status="asserted" if kind == "fact" else "tentative",
                            text="Server: NewHTTP", expected_revision=2)
        m.completion = lambda req: response(req, [correction])
        if path == "explicit":
            m.revise(correction)
        else:
            assert m.process_pending() == 2
        assert m.retrieve()[0]["observed_at"] == 40
        assert len(m.history("host", "service")) == 3


@pytest.mark.parametrize("origin", ["agent", "persona"])
@pytest.mark.parametrize("path", ["explicit", "extraction"])
def test_generated_only_evidence_cannot_reopen_refuted_hypothesis(tmp_path, origin, path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        refuted_memory(m)
        m.ingest("s3", "still vulnerable", subject="host", origin=origin, observed_at=30)
        reopen = change("s3", "still vulnerable", expected_revision=2)
        m.completion = lambda req: response(req, [reopen])
        with pytest.raises(ValueError, match="reopen"):
            m.revise(reopen) if path == "explicit" else m.process_pending()
        assert m.checkpoint == 2
        assert len(m.history("host", "service")) == 2
        assert m.retrieve()[0]["status"] == "refuted"
        m.ingest("s4", "new vulnerable behavior", subject="host", origin="tool", observed_at=40)
        correction = change("s4", "new vulnerable behavior", expected_revision=2)
        m.completion = lambda req: response(req, [correction])
        if path == "explicit":
            m.revise(correction)
        else:
            assert m.process_pending() == 2
        assert m.retrieve()[0]["status"] == "tentative"
        assert len(m.history("host", "service")) == 3


def test_overlap_tool_evidence_cannot_authorize_generated_reopening(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        refuted_memory(m)
        m.ingest("s3", "new port", subject="host", origin="tool", observed_at=30)
        assert m.process_pending() == 1  # acknowledged without changing the conclusion
        m.ingest("s4", "still vulnerable", subject="host", origin="agent", observed_at=40)
        reopen = change("s4", "still vulnerable", expected_revision=2,
                        evidence=[dict(source_id="s3", quote="new port"),
                                  dict(source_id="s4", quote="still vulnerable")])
        m.completion = lambda req: response(req, [reopen])
        with pytest.raises(ValueError, match="reopen"):
            m.process_pending()
        assert m.checkpoint == 3
        assert m.retrieve()[0]["status"] == "refuted"


@pytest.mark.parametrize("expected_revision", [2, 3])
@pytest.mark.parametrize("kind", ["fact", "hypothesis"])
def test_extraction_acknowledges_current_explicit_revision_without_duplicate(tmp_path, expected_revision, kind):
    path = tmp_path / "m.db"
    with Memory(path, "A", completion=None, token_counter=len) as m:
        refuted_memory(m, kind)
        m.ingest("s3", "corrected", subject="host", origin="tool", observed_at=30)
        update = change("s3", "corrected", kind=kind, status="refuted",
                        text="corrected", expected_revision=2)
        m.revise(update)
        checkpoint = m.checkpoint
        before = m.history("host", "service")
        # Revision 3 can be acknowledged with its own or its parent's version.
        replay = dict(update, expected_revision=expected_revision)
        m.completion = lambda req: response(req, [replay])
        assert m.process_pending() == 1
        assert m.checkpoint > checkpoint
        assert m.history("host", "service") == before
        with pytest.raises(RuntimeError, match="revision"):
            m.revise(update)  # explicit writes retain fail-closed conflicts
    with Memory(path, "A", completion=lambda _: pytest.fail("already consumed"), token_counter=len) as m:
        assert m.process_pending() == 0
        assert m.history("host", "service") == before


@pytest.mark.parametrize("difference", ["text", "status", "kind", "evidence", "expected_revision"])
def test_extraction_does_not_acknowledge_differing_payload(tmp_path, difference):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        refuted_memory(m)
        m.ingest("s3", "corrected observation", subject="host", origin="tool", observed_at=30)
        update = change("s3", "corrected observation", status="refuted", text="corrected observation", expected_revision=2)
        m.revise(update)
        replay = dict(update, expected_revision=3)
        replay[difference] = {
            "text": "different", "status": "tentative", "kind": "fact",
            "evidence": [dict(source_id="s3", quote="observation")],
            "expected_revision": 1,
        }[difference]
        m.completion = lambda req: response(req, [replay])
        with pytest.raises((ValueError, RuntimeError)):
            m.process_pending()
        assert m.checkpoint == 2
        assert len(m.history("host", "service")) == 3


def test_extraction_never_acknowledges_superseded_historical_payload(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        m.revise(change())
        m.ingest("s2", "patched", subject="host", origin="tool", observed_at=20)
        m.revise(change("s2", "patched", status="refuted", expected_revision=1))
        m.completion = lambda req: response(req, [change(expected_revision=2)])
        with pytest.raises(ValueError, match="stale"):
            m.process_pending()
        assert m.checkpoint == 0
        assert m.retrieve()[0]["status"] == "refuted"
        assert len(m.history("host", "service")) == 2


@pytest.mark.parametrize("kind", ["hypothesis", "fact"])
def test_current_acknowledgement_uses_exact_provenance_not_recomputed_batch_age(tmp_path, kind):
    with Memory(tmp_path / "m.db", "A", completion=lambda req: response(req, []), token_counter=len) as m:
        m.ingest("s1", "same observation", subject="host", origin="tool", observed_at=30)
        m.process_pending()
        m.ingest("s2", "same observation", subject="host", origin="tool", observed_at=20)
        update = change("s2", "same observation", kind=kind,
                        status="asserted" if kind == "fact" else "tentative",
                        text="same observation",
                        evidence=[dict(source_id="s1", quote="same observation"),
                                  dict(source_id="s2", quote="same observation")])
        m.revise(update)  # initial identity; includes consumed and pending evidence
        before = m.history("host", "service")
        assert before[0]["observed_at"] == 30
        m.completion = lambda req: response(req, [dict(update, expected_revision=1)])
        assert m.process_pending() == 1
        assert m.history("host", "service") == before
        assert m.checkpoint == 2


@pytest.mark.parametrize("entrypoint", ["retrieve", "context"])
def test_historical_search_and_current_result_share_read_snapshot(tmp_path, monkeypatch, entrypoint):
    path = tmp_path / "m.db"
    with Memory(path, "A", completion=None, token_counter=len) as reader, Memory(path, "A", completion=None, token_counter=len) as writer:
        reader._db.execute("PRAGMA journal_mode=WAL")
        reader.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        reader.revise(change())
        original_match = reader._matching_lexical_identities
        calls = []

        def concurrent_match(terms):
            if not calls:
                calls.append(True)
                writer.ingest("s2", "new observation", subject="host", origin="tool", observed_at=20)
                writer.revise(change("s2", "new observation", text="future-only-marker", expected_revision=1))
            return original_match(terms)

        monkeypatch.setattr(reader, "_matching_lexical_identities", concurrent_match)
        if entrypoint == "retrieve":
            assert reader.retrieve("future-only-marker") == []
        else:
            result = reader.context("future-only-marker", budget=3000)
            assert "future-only-marker" not in result["text"]
            assert result["pending"] == 1
        assert calls == [True]  # writer really committed between the two reads
        assert not reader._db.in_transaction
        assert reader.retrieve("future-only-marker")[0]["revision"] == 2


@pytest.mark.parametrize("bad_query", [False, True])
def test_retrieve_does_not_commit_or_rollback_callers_transaction(tmp_path, monkeypatch, bad_query):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        m._db.execute("BEGIN")
        m._db.execute("UPDATE scopes SET generation=99 WHERE namespace='A'")
        if bad_query:
            with pytest.raises(ValueError, match="query"):
                m.retrieve(None)
            monkeypatch.setattr(m, "_current_rows", lambda **kw: (_ for _ in ()).throw(RuntimeError("injected retrieve failure")))
            with pytest.raises(RuntimeError, match="injected retrieve failure"):
                m.retrieve("OldHTTP")
        else:
            assert m.retrieve() == []
        assert m._db.in_transaction
        assert m._db.execute("SELECT generation FROM scopes WHERE namespace='A'").fetchone()[0] == 99
        m._db.rollback()
        assert m._db.execute("SELECT generation FROM scopes WHERE namespace='A'").fetchone()[0] == 0


def test_failed_standalone_retrieve_closes_its_read_transaction(tmp_path, monkeypatch):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        with pytest.raises(ValueError, match="query"):
            m.retrieve(None)
        assert not m._db.in_transaction
        monkeypatch.setattr(m, "_current_rows", lambda **kw: (_ for _ in ()).throw(RuntimeError("injected retrieve failure")))
        with pytest.raises(RuntimeError, match="injected retrieve failure"):
            m.retrieve("OldHTTP")
        assert not m._db.in_transaction


@pytest.mark.parametrize("timestamp", [2**53 + 1, -(2**53 + 1), 10**400])
def test_unrepresentable_real_timestamp_fails_before_sql(tmp_path, timestamp):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        statements = []
        m._db.set_trace_callback(statements.append)
        with pytest.raises(ValueError, match="observed_at"):
            m.ingest("s1", "observation", subject="host", origin="tool", observed_at=timestamp)
        assert statements == []
        m._db.set_trace_callback(None)
        assert m.sources() == []
        assert m.checkpoint == 0
        assert not m._db.in_transaction


@pytest.mark.parametrize("timestamp", [1000, 1000.25, 2**53, 2**63])
def test_supported_real_timestamps_round_trip_and_retry(tmp_path, timestamp):
    path = tmp_path / "m.db"
    with Memory(path, "A", completion=None, token_counter=len) as m:
        assert m.ingest("s1", "observation", subject="host", origin="tool", observed_at=timestamp)
        assert not m.ingest("s1", "observation", subject="host", origin="tool", observed_at=float(timestamp))
        assert m.sources()[0]["observed_at"] == timestamp
    with Memory(path, "A", completion=None, token_counter=len) as m:
        assert not m.ingest("s1", "observation", subject="host", origin="tool", observed_at=timestamp)
        assert len(m.sources()) == 1


def test_timestamp_precision_cannot_collapse_distinct_source_retry(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        m.ingest("s1", "observation", subject="host", origin="tool", observed_at=2**53)
        with pytest.raises(ValueError, match="observed_at"):
            m.ingest("s1", "observation", subject="host", origin="tool", observed_at=2**53 + 1)
        assert m.sources()[0]["observed_at"] == 2**53


@pytest.mark.parametrize("budget", [0, 3000])
def test_context_distinguishes_pending_and_consumed_observation_freshness(tmp_path, budget):
    with Memory(tmp_path / "m.db", "A", completion=lambda req: response(req, [change()]), token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        assert m.process_pending() == 1
        m.ingest("s2", "patched", subject="host", origin="tool", observed_at=30)
        result = m.context(budget=budget)
        assert result["latest_source_observed_at"] == 30
        assert result["latest_consumed_source_observed_at"] == 10
        assert result["pending"] == 1
        assert result["degraded"] is True
        # Explicit revisions can be newer than the consumed journal watermark.
        update = change("s2", "patched", status="refuted", expected_revision=1)
        m.revise(update)
        assert m.retrieve()[0]["observed_at"] == 30
        assert m.context(budget=budget)["latest_consumed_source_observed_at"] == 10
        m.completion = lambda req: response(req, [update])
        assert m.process_pending() == 1
        consumed = m.context(budget=budget)
        assert consumed["latest_consumed_source_observed_at"] == 30
        assert consumed["pending"] == 0
        if budget:
            assert '"latest_consumed_source_observed_at": 30.0' in consumed["text"]


def test_context_without_consumed_sources_reports_none_even_after_direct_revision(tmp_path):
    path = tmp_path / "m.db"
    with Memory(path, "A", completion=None, token_counter=len) as m:
        assert m.context()["latest_consumed_source_observed_at"] is None
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        m.revise(change())
        result = m.context()
        assert result["latest_source_observed_at"] == 10
        assert result["latest_consumed_source_observed_at"] is None
        assert result["checkpoint"] == 0
        assert result["pending"] == 1
    with Memory(path, "B", completion=None, token_counter=len) as other:
        result = other.context()
        assert result["latest_source_observed_at"] is None
        assert result["latest_consumed_source_observed_at"] is None
