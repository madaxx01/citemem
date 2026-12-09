import pytest


def change(source_id="s1", quote="Server: OldHTTP", **overrides):
    item = dict(key="service", subject="host", text="OldHTTP may be vulnerable",
                kind="hypothesis", status="tentative", expected_revision=0,
                evidence=[dict(source_id=source_id, quote=quote)])
    item.update(overrides)
    return item


def response(request, changes):
    return dict(complete=True, processed_ids=[s["source_id"] for s in request["new_sources"]], changes=changes)


def test_bounded_extraction_restart_and_evidence_history(tmp_path):
    from citemem import Memory
    calls = []
    def complete(request):
        calls.append(request)
        return response(request, [change()])
    path = tmp_path / "memory.db"
    with Memory(path, "A", completion=complete, token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        m.ingest("s2", "second", subject="host", origin="user", observed_at=11)
        assert m.process_pending(max_sources=1) == 1
        assert m.checkpoint == 1
        assert len(calls[0]["new_sources"]) == 1
        assert calls[0]["overlap"] == []
        found = m.retrieve("OldHTTP")
        assert found[0]["revision"] == 1
        assert found[0]["status"] == "tentative"
        assert m.history("host", "service")[0]["evidence"][0]["origin"] == "tool"
        m.completion = lambda req: response(req, [])
        assert m.process_pending(max_sources=1, overlap=1) == 1
    with Memory(path, "A", completion=lambda _: pytest.fail("replayed provider"), token_counter=len) as m:
        assert m.process_pending() == 0
        assert len(m.history("host", "service")) == 1
    with Memory(path, "B", completion=None, token_counter=len) as b:
        assert b.retrieve("OldHTTP") == []
        assert b.history("host", "service") == []


def test_immutable_scoped_journal_restart(tmp_path):
    from citemem import Memory

    path = tmp_path / "memory.db"
    with Memory(path, "A", completion=lambda request: None, token_counter=len) as a:
        assert a.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10) is True
        assert a.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10) is False
        with pytest.raises(ValueError, match="collision"):
            a.ingest("s1", "different", subject="host", origin="tool", observed_at=10)
        assert a.sources()[0]["text"] == "Server: OldHTTP"
        assert a.checkpoint == 0
    with Memory(path, "B", completion=None, token_counter=len) as b:
        assert b.sources() == []
        assert b.ingest("s1", "B only", subject="host", origin="user", observed_at=11)
    with Memory(path, "A", completion=None, token_counter=len) as a:
        assert [s["text"] for s in a.sources()] == ["Server: OldHTTP"]
