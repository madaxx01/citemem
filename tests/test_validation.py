import copy
import pytest
from citemem import Memory
from test_memory import change, response


@pytest.mark.parametrize("bad", [
    None, {}, {"complete": False, "processed_ids": ["s1"], "changes": []},
    {"complete": True, "processed_ids": [], "changes": []},
    {"complete": True, "processed_ids": ["s1", "s1"], "changes": []},
    {"complete": True, "processed_ids": ["s1"], "changes": [], "extra": 1},
    {"complete": True, "processed_ids": ["s1"], "changes": "wrong"},
])
def test_invalid_response_stays_pending(tmp_path, bad):
    with Memory(tmp_path / "m.db", "A", completion=lambda _: bad, token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        with pytest.raises(ValueError):
            m.process_pending()
        assert m.checkpoint == 0
        assert m.retrieve() == []
        m.completion = lambda req: response(req, [change()])
        assert m.process_pending() == 1


@pytest.mark.parametrize("override", [
    dict(evidence=[]), dict(evidence=[dict(source_id="B-only", quote="Server: OldHTTP")]),
    dict(evidence=[dict(source_id="s1", quote="fabricated")]),
    dict(evidence=[dict(source_id="s1", quote="")]),
    dict(subject="other-person"), dict(kind="hypothesis", status="verified"),
    dict(kind="unknown"), dict(kind=[]), dict(status={}), dict(status="unknown"), dict(expected_revision=True),
    dict(expected_revision=-1), dict(extra="ignored?"), dict(text=""),
    dict(kind="fact", status="asserted", text="Unsupported inferred fact"),
])
def test_reject_ineligible_evidence_atomically(tmp_path, override):
    path = tmp_path / "m.db"
    with Memory(path, "B", completion=None, token_counter=len) as b:
        b.ingest("B-only", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
    with Memory(path, "A", completion=lambda req: response(req, [change(key="valid"), change(**override)]), token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        with pytest.raises(ValueError):
            m.process_pending()
        assert m.checkpoint == 0
        assert m.retrieve() == []


@pytest.mark.parametrize("origin", ["agent", "persona"])
def test_generated_claims_cannot_be_asserted_observations(tmp_path, origin):
    with Memory(tmp_path / "m.db", "A", completion=lambda req: response(req, [change(kind="fact", status="asserted", text="Server: OldHTTP")]), token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin=origin, observed_at=10)
        with pytest.raises(ValueError):
            m.process_pending()
        assert m.checkpoint == 0


def test_overlap_is_context_only_not_new_support(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=lambda req: response(req, []), token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        m.process_pending()
        m.ingest("s2", "unrelated", subject="host", origin="tool", observed_at=11)
        def complete(req):
            assert req["overlap"][0]["source_id"] == "s1"
            return response(req, [change()])
        m.completion = complete
        with pytest.raises(ValueError, match="new source"):
            m.process_pending(overlap=1)
        assert m.checkpoint == 1


def test_asserted_fact_requires_direct_new_quote(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=lambda req: response(req, [change(kind="fact", status="asserted", text="Server: OldHTTP")]), token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        m.process_pending()
        assert m.retrieve()[0]["status"] == "asserted"
