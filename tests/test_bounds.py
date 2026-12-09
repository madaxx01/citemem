import math
import pytest
from citemem import Memory
from test_memory import change, response
from test_revisions import seed


@pytest.mark.parametrize("fields", [dict(observed_at=None), dict(observed_at=float("nan")), dict(observed_at=float("inf")), dict(observed_at=True), dict(observed_at="yesterday"), dict(origin="assistant"), dict(subject=""), dict(source_id=""), dict(text="")])
def test_invalid_source_metadata_is_not_journaled(tmp_path, fields):
    data = dict(source_id="s1", text="claim", subject="host", origin="tool", observed_at=10)
    data.update(fields)
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        with pytest.raises(ValueError):
            m.ingest(**data)
        assert m.sources() == []


@pytest.mark.parametrize("limits", [dict(max_sources=0), dict(max_sources=-1), dict(overlap=-1), dict(max_chars=0), dict(max_current=-1)])
def test_invalid_extraction_bounds_fail_before_provider(tmp_path, limits):
    with Memory(tmp_path / "m.db", "A", completion=lambda _: pytest.fail("provider called"), token_counter=len) as m:
        m.ingest("s1", "claim", subject="host", origin="tool", observed_at=10)
        with pytest.raises(ValueError):
            m.process_pending(**limits)
        assert m.checkpoint == 0


def test_oversize_source_stays_pending_without_truncation(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=lambda _: pytest.fail("provider called"), token_counter=len) as m:
        m.ingest("s1", "x" * 1000, subject="host", origin="tool", observed_at=10)
        with pytest.raises(ValueError, match="max_chars"):
            m.process_pending(max_chars=300)
        assert m.checkpoint == 0
        assert len(m.sources()[0]["text"]) == 1000


def test_snapshot_has_bounded_current_state_for_corrections(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        seed(m)
        m.ingest("s2", "patched", subject="host", origin="tool", observed_at=20)
        def provider(req):
            assert req["current"][0]["revision"] == 1
            assert req["current_omitted"] == 0
            assert req["overlap_context_only"] is True
            return response(req, [change("s2", "patched", expected_revision=req["current"][0]["revision"], status="refuted")])
        m.completion = provider
        assert m.process_pending(max_current=1) == 1
        assert m.retrieve()[0]["status"] == "refuted"


def test_missing_provider_leaves_pending_with_clear_error(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        m.ingest("s1", "claim", subject="host", origin="tool", observed_at=10)
        with pytest.raises(ValueError, match="completion"):
            m.process_pending()
        assert m.checkpoint == 0
