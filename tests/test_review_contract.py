"""Independent acceptance checks: provenance is not verification."""
import pytest

from citemem import Memory
from test_memory import change, response


@pytest.mark.parametrize("origin", ["user", "tool"])
def test_quoted_observation_cannot_be_self_certified_verified(tmp_path, origin):
    with Memory(tmp_path / "review.db", "A", completion=None, token_counter=len) as memory:
        memory.ingest("s1", "Server: OldHTTP", subject="host", origin=origin, observed_at=10)
        candidate = change(kind="fact", status="verified", text="Server: OldHTTP")
        memory.completion = lambda request: response(request, [candidate])
        with pytest.raises(ValueError):
            memory.process_pending()
        assert memory.checkpoint == 0
        assert memory.retrieve() == []
        with pytest.raises(ValueError):
            memory.revise(candidate)
        assert memory.history("host", "service") == []


@pytest.mark.parametrize("origin", ["user", "tool"])
def test_quoted_observation_is_asserted_with_provenance(tmp_path, origin):
    with Memory(tmp_path / "review.db", "A", completion=None, token_counter=len) as memory:
        memory.ingest("s1", "Server: OldHTTP", subject="host", origin=origin, observed_at=10)
        candidate = change(kind="fact", status="asserted", text="Server: OldHTTP")
        memory.completion = lambda request: response(request, [candidate])
        assert memory.process_pending() == 1
        record = memory.retrieve()[0]
        assert record["status"] == "asserted"
        assert record["evidence"][0]["origin"] == origin
        assert record["evidence"][0]["quote"] == "Server: OldHTTP"
