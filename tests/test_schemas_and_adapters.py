"""TDD tests for built-in JSON Schema helpers and optional LLM provider adapters."""
import importlib.util
import json
from pathlib import Path
import sys
import types
import pytest

import citemem
from citemem import Memory


ROOT = Path(__file__).resolve().parents[1]


def _load_adapter(filename: str):
    path = ROOT / "examples" / "adapters" / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_completion_and_summary_json_schemas_are_strict_and_exported():
    assert "completion_response_schema" in citemem.__all__
    assert "summary_response_schema" in citemem.__all__

    comp_schema = citemem.completion_response_schema()
    assert comp_schema["type"] == "object"
    assert comp_schema["additionalProperties"] is False
    assert set(comp_schema["required"]) == {"complete", "processed_ids", "changes"}
    # Strictly JSON-serializable for OpenAI/Anthropic/Gemini structured outputs
    roundtrip = json.loads(json.dumps(comp_schema))
    assert roundtrip == comp_schema

    change_schema = comp_schema["properties"]["changes"]["items"]
    assert change_schema["additionalProperties"] is False
    assert set(change_schema["required"]) == {
        "key", "subject", "text", "kind", "status", "expected_revision", "evidence"
    }
    assert set(change_schema["properties"]["kind"]["enum"]) == {"hypothesis", "fact"}
    # Verified is deliberately excluded from extraction schema
    assert "verified" not in change_schema["properties"]["status"]["enum"]
    assert set(change_schema["properties"]["status"]["enum"]) == {"tentative", "asserted", "refuted"}

    ev_schema = change_schema["properties"]["evidence"]["items"]
    assert ev_schema["additionalProperties"] is False
    assert set(ev_schema["required"]) == {"source_id", "quote"}

    sum_schema = citemem.summary_response_schema()
    assert sum_schema["type"] == "object"
    assert sum_schema["additionalProperties"] is False
    assert set(sum_schema["required"]) == {"complete", "text", "based_on"}
    dep_schema = sum_schema["properties"]["based_on"]["items"]
    assert dep_schema["additionalProperties"] is False
    assert set(dep_schema["required"]) == {"subject", "key", "revision"}
    assert json.loads(json.dumps(sum_schema)) == sum_schema


def test_openai_adapter_recipe_works_end_to_end_with_stub_client(tmp_path):
    mod = _load_adapter("openai_adapter.py")
    captured = {}

    class StubResponses:
        def create(self, **kwargs):
            captured.update(kwargs)
            payload = {
                "complete": True,
                "processed_ids": ["s1"],
                "changes": [{
                    "key": "banner",
                    "subject": "host:web-1",
                    "text": "Server: OldHTTP/1.0",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}],
                }],
            }
            return types.SimpleNamespace(output_text=json.dumps(payload))

    stub_client = types.SimpleNamespace(responses=StubResponses())
    adapter = mod.make_openai_completion(stub_client, model="gpt-4.1-mini")

    with Memory(tmp_path / "openai.db", "ns-1", completion=adapter, token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP/1.0", subject="host:web-1", origin="tool", observed_at=100)
        assert m.process_pending() == 1
        assert m.retrieve("OldHTTP")[0]["status"] == "asserted"

    assert captured["model"] == "gpt-4.1-mini"
    assert captured["text"]["format"]["strict"] is True
    assert captured["text"]["format"]["schema"] == citemem.completion_response_schema()


def test_anthropic_adapter_recipe_works_end_to_end_with_stub_client(tmp_path):
    mod = _load_adapter("anthropic_adapter.py")
    captured = {}

    class StubMessages:
        def create(self, **kwargs):
            captured.update(kwargs)
            tool_input = {
                "complete": True,
                "processed_ids": ["s1"],
                "changes": [{
                    "key": "root-cause",
                    "subject": "service:api",
                    "text": "Elevated latency suggests DNS timeout",
                    "kind": "hypothesis",
                    "status": "tentative",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "s1", "quote": "DNS timeout in us-east-1c"}],
                }],
            }
            block = types.SimpleNamespace(type="tool_use", name="record_memory_updates", input=tool_input)
            return types.SimpleNamespace(content=[block])

    stub_client = types.SimpleNamespace(messages=StubMessages())
    adapter = mod.make_anthropic_completion(stub_client, model="claude-sonnet-4-5")

    with Memory(tmp_path / "anthropic.db", "ns-1", completion=adapter, token_counter=len) as m:
        m.ingest("s1", "DNS timeout in us-east-1c", subject="service:api", origin="tool", observed_at=100)
        assert m.process_pending() == 1
        assert m.retrieve("DNS")[0]["status"] == "tentative"

    assert captured["model"] == "claude-sonnet-4-5"
    assert captured["tools"][0]["input_schema"] == citemem.completion_response_schema()


def test_gemini_adapter_recipe_works_end_to_end_with_stub_client(tmp_path):
    mod = _load_adapter("gemini_adapter.py")
    captured = {}

    class StubModels:
        def generate_content(self, **kwargs):
            captured.update(kwargs)
            payload = {
                "complete": True,
                "processed_ids": ["s1"],
                "changes": [{
                    "key": "recipient",
                    "subject": "Acme Studio",
                    "text": "Priya Shah",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "s1", "quote": "Priya Shah"}],
                }],
            }
            return types.SimpleNamespace(text=json.dumps(payload))

    stub_client = types.SimpleNamespace(models=StubModels())
    adapter = mod.make_gemini_completion(stub_client, model="gemini-2.5-flash")

    with Memory(tmp_path / "gemini.db", "ns-1", completion=adapter, token_counter=len) as m:
        m.ingest("s1", "Send proposal to Priya Shah", subject="Acme Studio", origin="user", observed_at=100)
        assert m.process_pending() == 1
        assert m.retrieve("Priya")[0]["text"] == "Priya Shah"

    assert captured["model"] == "gemini-2.5-flash"
    assert captured["config"]["response_mime_type"] == "application/json"
    assert captured["config"]["response_json_schema"] == citemem.completion_response_schema()


def test_tiktoken_counter_recipe_wraps_encoding_object():
    mod = _load_adapter("tiktoken_counter.py")

    class StubEncoding:
        name = "cl100k_base"
        def encode(self, text, disallowed_special=()):
            return text.split()

    counter, counter_name = mod.make_tiktoken_counter(encoding=StubEncoding())
    assert counter("hello world from citemem") == 4
    assert counter_name == "tiktoken:cl100k_base"
