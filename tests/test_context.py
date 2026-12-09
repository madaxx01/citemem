import pytest
from citemem import Memory
from test_memory import change, response
from test_revisions import seed


def test_corrected_context_is_counted_rendered_scoped_and_explicit(tmp_path):
    path = tmp_path / "m.db"
    seen = []
    def counter(text):
        seen.append(text)
        return len(text)
    with Memory(path, "A", completion=None, token_counter=counter, counter_name="fixture-characters") as m:
        seed(m)
        m.ingest("s2", "Probe: patched proxy", subject="host", origin="tool", observed_at=20)
        m.completion = lambda req: response(req, [change("s2", "Probe: patched proxy", expected_revision=1, status="refuted", text="Patched proxy, not vulnerable")])
        m.process_pending()
        assert m.retrieve("OldHTTP")[0]["status"] == "refuted"
        result = m.context("OldHTTP", budget=3000)
        assert result["count"] == len(result["text"])
        assert result["text"] in seen
        assert "Patched proxy, not vulnerable" in result["text"]
        assert "OldHTTP may be vulnerable" not in result["text"]
        assert "refuted" in result["text"] and "s2" in result["text"]
        assert "fixture-characters" in result["text"]
        assert "observed_at" in result["text"] and "pending" in result["text"]
        assert result["omitted"] == 0
        assert result["derived_artifacts"] == []
        assert result["pending"] == 0
        m.ingest("s3", "unprocessed", subject="host", origin="tool", observed_at=30)
        assert m.context(budget=3000)["pending"] == 1
    with Memory(path, "B", completion=None, token_counter=len) as b:
        result = b.context(budget=3000)
        assert "patched" not in result["text"].casefold()
        assert result["pending"] == 0


@pytest.mark.parametrize("budget", [0, 1, 80, 250, 700])
def test_small_budgets_never_overflow_or_silently_hide_omissions(tmp_path, budget):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=len) as m:
        seed(m)
        result = m.context(budget=budget)
        assert len(result["text"]) == result["count"] <= budget
        assert result["counter"] == "unverified injected counter"
        if result["omitted"]:
            assert result["degraded"] is True
        if not result["text"]:
            assert result["metadata_omitted"] is True
            assert result["omitted"] == 1


def test_counter_without_valid_count_fails_closed(tmp_path):
    with Memory(tmp_path / "m.db", "A", completion=None, token_counter=lambda _: -1) as m:
        with pytest.raises(ValueError, match="counter"):
            m.context(budget=100)
