import pytest
from citemem import Memory
from test_memory import change, response


def seed(m):
    m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
    m.completion = lambda req: response(req, [change()])
    m.process_pending()


def test_explicit_revision_refutes_and_keeps_history(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        seed(m)
        m.ingest("s2", "Probe: patched proxy", subject="host", origin="tool", observed_at=20)
        correction = change("s2", "Probe: patched proxy", status="refuted", text="OldHTTP banner was misleading; patched proxy", expected_revision=1)
        assert m.revise(correction)["revision"] == 2
        assert m.retrieve("service")[0]["status"] == "refuted"
        assert len(m.retrieve()) == 1
        history = m.history("host", "service")
        assert [h["revision"] for h in history] == [1, 2]
        assert history[0]["evidence"][0]["quote"] == "Server: OldHTTP"
        assert history[0]["superseded"] is True
        assert history[1]["superseded"] is False
        assert m.checkpoint == 1  # explicit changes do not consume journal
        with pytest.raises(RuntimeError, match="revision"):
            m.revise(correction)


@pytest.mark.parametrize("timestamp", [5, 10])
def test_temporal_replay_cannot_resurrect_newer_state(tmp_path, timestamp):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        seed(m)
        m.ingest("older", "old claim", subject="host", origin="tool", observed_at=timestamp)
        stale = change("older", "old claim", expected_revision=1)
        m.completion = lambda req: response(req, [stale])
        with pytest.raises(ValueError, match="stale"):
            m.process_pending()
        with pytest.raises(ValueError, match="stale"):
            m.revise(stale)
        assert m.checkpoint == 1
        assert len(m.history("host", "service")) == 1


def test_hypothesis_kind_cannot_be_laundered_to_fact(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        seed(m)
        m.ingest("s2", "confirmed", subject="host", origin="tool", observed_at=20)
        with pytest.raises(ValueError, match="kind"):
            m.revise(change("s2", "confirmed", kind="fact", status="asserted", text="confirmed", expected_revision=1))


def test_reprocessing_evidence_cannot_resurrect_refuted_hypothesis(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        seed(m)
        m.ingest("s2", "patched", subject="host", origin="tool", observed_at=20)
        m.revise(change("s2", "patched", expected_revision=1, status="refuted"))
        m.completion = lambda req: response(req, [change("s2", "patched", expected_revision=2)])
        with pytest.raises(ValueError, match="stale"):
            m.process_pending()
        assert m.retrieve()[0]["status"] == "refuted"
        m.completion = lambda req: response(req, [])
        assert m.process_pending() == 1
