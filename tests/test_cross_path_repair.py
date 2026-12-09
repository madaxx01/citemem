"""Cross-path evidence/replay regressions; real SQLite, no live provider."""
import copy
import sqlite3

import pytest

from citemem import Memory
from test_memory import change, response
from test_review_remediation import refuted_memory


@pytest.mark.parametrize("expected_revision", [0, 1])
def test_exact_fact_replay_can_quote_consumed_source(tmp_path, expected_revision):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=lambda req: response(req, []), token_counter=len) as m:
        m.ingest("s1", "direct quotation", subject="host", origin="tool", observed_at=10)
        assert m.process_pending() == 1
        m.ingest("s2", "corroboration", subject="host", origin="user", observed_at=20)
        update = change(kind="fact", status="asserted", text="direct quotation", evidence=[
            dict(source_id="s1", quote="direct quotation"),
            dict(source_id="s2", quote="corroboration"),
        ])
        m.revise(update)
        before = m.history("host", "service")
        assert before[0]["observed_at"] == 10
    # Replay is checked against persisted current state, not request.current.
    with Memory(database, "A", completion=None, token_counter=len) as m:
        m.completion = lambda req: response(req, [dict(update, expected_revision=expected_revision)])
        assert m.process_pending(max_current=0) == 1
        assert m.checkpoint == 2
        assert m.history("host", "service") == before
    with Memory(database, "A", completion=lambda _: pytest.fail("already consumed"), token_counter=len) as m:
        assert m.process_pending() == 0
        assert m.history("host", "service") == before


@pytest.mark.parametrize("origin", ["agent", "persona"])
@pytest.mark.parametrize("path", ["explicit", "extraction"])
def test_mixed_reopening_observation_time_does_not_follow_speculation(tmp_path, origin, path):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=None, token_counter=len) as m:
        refuted_memory(m)
        m.ingest("s3", "new port", subject="host", origin="tool", observed_at=30)
        m.ingest("s4", "still vulnerable", subject="host", origin=origin, observed_at=50)
        reopen = change(expected_revision=2, evidence=[
            dict(source_id="s3", quote="new port"),
            dict(source_id="s4", quote="still vulnerable"),
        ])
        m.completion = lambda req: response(req, [reopen])
        if path == "explicit":
            m.revise(reopen)
        assert m.process_pending() == 2
        assert m.retrieve()[0]["observed_at"] == 30
        assert m.retrieve()[0]["evidence"][1]["observed_at"] == 50
    with Memory(database, "A", completion=None, token_counter=len) as m:
        # A later journal arrival is newer observationally, despite earlier time
        # than the generated message; both public write paths must accept it.
        m.ingest("s5", "probe disproves", subject="host", origin="tool", observed_at=40)
        refute = change("s5", "probe disproves", status="refuted", expected_revision=3)
        m.completion = lambda req: response(req, [refute])
        if path == "explicit":
            m.revise(refute)
        assert m.process_pending() == 1
        assert m.retrieve()[0]["status"] == "refuted"
        assert m.retrieve()[0]["observed_at"] == 40
        assert len(m.history("host", "service")) == 4


@pytest.mark.parametrize("origin", ["agent", "persona"])
@pytest.mark.parametrize("path", ["explicit", "extraction"])
@pytest.mark.parametrize("prior_observation", [False, True])
def test_observational_refutation_outranks_generated_only_timestamp(tmp_path, origin, path, prior_observation):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=lambda req: response(req, []), token_counter=len) as m:
        revision = 0
        if prior_observation:
            m.ingest("s0", "observed port", subject="host", origin="tool", observed_at=30)
            m.revise(change("s0", "observed port"))
            revision = 1
        m.ingest("s1", "possibly vulnerable", subject="host", origin=origin, observed_at=50)
        m.revise(change("s1", "possibly vulnerable", expected_revision=revision))
        revision += 1
        m.process_pending()
        assert m.retrieve()[0]["observed_at"] == 50
    with Memory(database, "A", completion=None, token_counter=len) as m:
        before = m.history("host", "service")
        checkpoint = m.checkpoint
        if prior_observation:
            # A generated-only revision must NOT erase older observational
            # authority, nor can a fresh bundle launder an equal-time source.
            m.ingest("stale", "old probe", subject="host", origin="tool", observed_at=30)
            m.ingest("new", "unrelated probe", subject="host", origin="tool", observed_at=60)
            stale = change(status="refuted", expected_revision=revision, evidence=[
                dict(source_id="stale", quote="old probe"),
                dict(source_id="new", quote="unrelated probe"),
            ])
            m.completion = lambda req: response(req, [stale])
            with pytest.raises(ValueError, match="stale"):
                m.revise(stale) if path == "explicit" else m.process_pending()
            assert m.history("host", "service") == before
            assert m.checkpoint == checkpoint
        m.ingest("refute", "probe disproves", subject="host", origin="tool", observed_at=40)
        refute = change("refute", "probe disproves", status="refuted", expected_revision=revision)
        m.completion = lambda req: response(req, [refute])
        if path == "explicit":
            m.revise(refute)
        assert m.process_pending() == (3 if prior_observation else 1)
        assert m.retrieve()[0]["status"] == "refuted"
        assert m.retrieve()[0]["observed_at"] == 40
        assert len(m.history("host", "service")) == revision + 1


@pytest.mark.parametrize("origin", ["agent", "persona"])
@pytest.mark.parametrize("path", ["explicit", "extraction"])
def test_consumed_observation_cannot_reopen_with_pending_speculation(tmp_path, origin, path):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=None, token_counter=len) as m:
        refuted_memory(m)
        m.ingest("s3", "new port", subject="host", origin="tool", observed_at=30)
        assert m.process_pending() == 1
        m.ingest("s4", "still vulnerable", subject="host", origin=origin, observed_at=40)
        reopen = change(expected_revision=2, evidence=[
            dict(source_id="s3", quote="new port"),
            dict(source_id="s4", quote="still vulnerable"),
        ])
        before = m.history("host", "service")
        generation = m._db.execute("SELECT generation FROM scopes WHERE namespace='A'").fetchone()[0]
        m.completion = lambda req: response(req, [reopen])
        with pytest.raises(ValueError, match="reopen"):
            m.revise(reopen) if path == "explicit" else m.process_pending()
        assert m.checkpoint == 3
        assert m.history("host", "service") == before
        assert m._db.execute("SELECT generation FROM scopes WHERE namespace='A'").fetchone()[0] == generation
        assert not m._db.in_transaction
    with Memory(database, "A", completion=None, token_counter=len) as m:
        assert m.checkpoint == 3
        assert m.history("host", "service") == before
        m.ingest("s5", "new vulnerable behavior", subject="host", origin="tool", observed_at=50)
        genuine = change("s5", "new vulnerable behavior", expected_revision=2)
        m.completion = lambda req: response(req, [genuine])
        if path == "explicit":
            m.revise(genuine)
            assert m.checkpoint == 3
        assert m.process_pending() == 2
        assert m.retrieve()[0]["status"] == "tentative"
        assert len(m.history("host", "service")) == 3


def mixed_fact(m):
    m.completion = lambda req: response(req, [])
    m.ingest("s1", "direct quotation", subject="host", origin="tool", observed_at=10)
    m.process_pending()
    m.ingest("s2", "corroboration", subject="host", origin="user", observed_at=20)
    item = change(kind="fact", status="asserted", text="direct quotation", evidence=[
        dict(source_id="s1", quote="direct quotation"),
        dict(source_id="s2", quote="corroboration"),
    ])
    m.revise(item)
    return dict(item, expected_revision=1)


@pytest.mark.parametrize("difference", [
    "text", "status", "kind", "subject", "key", "quote", "source_id",
    "evidence_order", "forged_timestamp", "expected_revision", "boolean_revision",
    "extra_field", "duplicate_change", "incomplete", "malformed_sibling",
    "overlap_only", "missing_overlap", "new_matching_text",
])
def test_mixed_fact_acknowledgement_does_not_bypass_validation(tmp_path, difference):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        replay = mixed_fact(m)
        if difference == "overlap_only":
            m.process_pending()
            m.ingest("s3", "irrelevant", subject="host", origin="tool", observed_at=30)
        checkpoint = m.checkpoint
        before = m.history("host", "service")
        journal = m.sources()
        item = copy.deepcopy(replay)
        if difference in {"text", "subject", "key"}:
            item[difference] = "different"
        elif difference == "new_matching_text":
            item["text"] = "corroboration"
        elif difference == "status":
            item["status"] = "refuted"
        elif difference == "kind":
            item.update(kind="hypothesis", status="tentative")
        elif difference == "quote":
            item["evidence"][0]["quote"] = "quotation"  # real substring, not exact provenance
        elif difference == "source_id":
            item["evidence"][0]["source_id"] = "foreign"
        elif difference == "evidence_order":
            item["evidence"].reverse()
        elif difference == "forged_timestamp":
            item["evidence"][0]["observed_at"] = 99
        elif difference == "expected_revision":
            item["expected_revision"] = 2
        elif difference == "boolean_revision":
            item["expected_revision"] = True
        elif difference == "extra_field":
            item["namespace"] = "B"

        def complete(req):
            answer = response(req, [item])
            if difference == "duplicate_change":
                answer["changes"].append(copy.deepcopy(item))
            elif difference == "malformed_sibling":
                answer["changes"].append({"key": "other"})
            elif difference == "incomplete":
                answer["complete"] = False
            # Forging the detached provider view must not confer authority.
            req["current"] = [dict(item, revision=item["expected_revision"])]
            return answer

        m.completion = complete
        with pytest.raises((ValueError, RuntimeError)):
            m.process_pending(overlap=0 if difference == "missing_overlap" else 4)
        assert m.checkpoint == checkpoint
        assert m.history("host", "service") == before
        assert m.sources() == journal
        assert not m._db.in_transaction


@pytest.mark.parametrize("origin", ["agent", "persona"])
def test_mixed_fact_replay_cannot_import_foreign_namespace_provenance(tmp_path, origin):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=None, token_counter=len) as a:
        replay = mixed_fact(a)
        before = a.history("host", "service")
        with Memory(database, "B", completion=None, token_counter=len) as b:
            # Identical IDs/text but generated local origin, not A's authority.
            b.ingest("s1", "direct quotation", subject="host", origin=origin, observed_at=10)
            b.ingest("s2", "corroboration", subject="host", origin="tool", observed_at=20)
            b.completion = lambda req: response(req, [replay])
            with pytest.raises(ValueError, match="generated"):
                b.process_pending()
            assert b.checkpoint == 0
            assert b.retrieve() == []
        assert a.history("host", "service") == before
        assert a.checkpoint == 1


def test_mixed_fact_replay_obeys_generation_guard(tmp_path):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=None, token_counter=len) as reader, Memory(
            database, "A", completion=None, token_counter=len) as writer:
        replay = mixed_fact(reader)

        def complete(req):
            writer.ingest("s3", "corrected quotation", subject="host", origin="tool", observed_at=30)
            writer.revise(change("s3", "corrected quotation", text="corrected quotation",
                                 kind="fact", status="asserted", expected_revision=1))
            return response(req, [replay])

        reader.completion = complete
        with pytest.raises(RuntimeError, match="snapshot conflict"):
            reader.process_pending(max_current=0)
        assert reader.checkpoint == 1
        assert reader.retrieve()[0]["text"] == "corrected quotation"
        assert len(reader.history("host", "service")) == 2


def test_acknowledgement_and_new_revision_roll_back_with_checkpoint_failure(tmp_path):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=None, token_counter=len) as m:
        replay = mixed_fact(m)
        other = change("s2", "corroboration", key="other", text="corroboration",
                       kind="fact", status="asserted")
        before = m.history("host", "service")
        m.completion = lambda req: response(req, [replay, other])
        m._db.execute("""CREATE TRIGGER fail_checkpoint BEFORE UPDATE ON scopes
                         BEGIN SELECT RAISE(ABORT, 'injected checkpoint failure'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            m.process_pending()
        assert m.history("host", "service") == before
        assert m.history("host", "other") == []
        assert m.checkpoint == 1
        assert not m._db.in_transaction
        m._db.execute("DROP TRIGGER fail_checkpoint")
    with Memory(database, "A", completion=lambda req: response(req, [replay, other]), token_counter=len) as m:
        assert m.process_pending() == 1
        assert m.history("host", "service") == before
        assert len(m.history("host", "other")) == 1
        assert m.checkpoint == 2


def test_explicit_reopening_holds_write_lock_during_evidence_resolution(tmp_path, monkeypatch):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=None, token_counter=len) as m, Memory(
            database, "A", completion=lambda req: response(req, []), token_counter=len) as consumer:
        refuted_memory(m)
        m.ingest("s3", "new observation", subject="host", origin="tool", observed_at=30)
        consumer._db.execute("PRAGMA busy_timeout=0")
        original_sources = m._sources_by_evidence
        calls = []

        def concurrent_sources(evidence_items):
            calls.append(True)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                consumer.process_pending()
            return original_sources(evidence_items)

        monkeypatch.setattr(m, "_sources_by_evidence", concurrent_sources)
        m.revise(change("s3", "new observation", expected_revision=2))
        assert calls == [True]
        assert m.checkpoint == 2
        assert m.retrieve()[0]["status"] == "tentative"
        assert consumer.process_pending() == 1


def test_explicit_reopening_sql_failure_rolls_back_and_retries_after_restart(tmp_path):
    database = tmp_path / "m.db"
    with Memory(database, "A", completion=None, token_counter=len) as m:
        refuted_memory(m)
        m.ingest("s3", "new observation", subject="host", origin="tool", observed_at=30)
        reopen = change("s3", "new observation", expected_revision=2)
        before = m.history("host", "service")
        state = tuple(m._db.execute("SELECT checkpoint,generation FROM scopes WHERE namespace='A'").fetchone())
        m._db.execute("""CREATE TRIGGER fail_generation BEFORE UPDATE ON scopes
                         BEGIN SELECT RAISE(ABORT, 'injected generation failure'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            m.revise(reopen)
        assert m.history("host", "service") == before
        assert tuple(m._db.execute("SELECT checkpoint,generation FROM scopes WHERE namespace='A'").fetchone()) == state
        assert not m._db.in_transaction
        m._db.execute("DROP TRIGGER fail_generation")
    with Memory(database, "A", completion=lambda req: response(req, [reopen]), token_counter=len) as m:
        assert m.history("host", "service") == before
        assert m.revise(reopen)["revision"] == 3
        assert m.checkpoint == 2
        assert m.process_pending() == 1
        assert len(m.history("host", "service")) == 3


@pytest.mark.parametrize("path", ["explicit", "extraction"])
@pytest.mark.parametrize("stale_time", [29, 30])
def test_mixed_hypothesis_rejects_stale_observation_bundled_with_newer_probe(tmp_path, path, stale_time):
    with Memory(tmp_path / "m.db", "A", completion=lambda req: response(req, []), token_counter=len) as m:
        m.ingest("s1", "port", subject="host", origin="tool", observed_at=30)
        m.ingest("s2", "speculation", subject="host", origin="agent", observed_at=50)
        m.revise(change(evidence=[dict(source_id="s1", quote="port"),
                                  dict(source_id="s2", quote="speculation")]))
        m.process_pending()
        m.ingest("s3", "old probe", subject="host", origin="tool", observed_at=stale_time)
        m.ingest("s4", "new unrelated probe", subject="host", origin="tool", observed_at=60)
        stale = change(status="refuted", expected_revision=1, evidence=[
            dict(source_id="s3", quote="old probe"),
            dict(source_id="s4", quote="new unrelated probe"),
        ])
        m.completion = lambda req: response(req, [stale])
        with pytest.raises(ValueError, match="stale"):
            m.revise(stale) if path == "explicit" else m.process_pending()
        assert m.checkpoint == 2
        assert len(m.history("host", "service")) == 1
        assert m.retrieve()[0]["status"] == "tentative"


def test_consumed_sources_remain_usable_for_ordinary_explicit_corrections(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=lambda req: response(req, []), token_counter=len) as m:
        m.ingest("s1", "first", subject="host", origin="tool", observed_at=10)
        m.process_pending()
        m.revise(change("s1", "first"))
        m.ingest("s2", "second", subject="host", origin="tool", observed_at=20)
        m.process_pending()
        m.revise(change("s2", "second", expected_revision=1))
        assert m.checkpoint == 2
        assert m.retrieve()[0]["revision"] == 2
        assert m.retrieve()[0]["observed_at"] == 20
        with pytest.raises(ValueError, match="stale"):
            m.revise(change("s1", "first", expected_revision=2))
