# Roadmap

`citemem` keeps its core small, zero-dependency, and rock-solid on SQLite. The items below represent planned post-v0.2 capabilities once the public API settles:

## 1. Scaling Lexical Search — Optional SQLite FTS5 Trigram Prefiltering
- Current lexical retrieval scans scoped `revisions(subject, key, text)` in Python, which is simple, exact, and fast up to a few thousand records per namespace.
- Planned improvement: add an optional/auto-detected SQLite FTS5 `trigram` virtual table to prefilter candidate `(subject, key)` identities for query terms of length ≥ 3 while preserving exact arbitrary-substring semantics (`all(t in haystack)`) and falling back transparently for shorter terms or SQLite builds without FTS5.

## 2. Scaling Semantic Retrieval — Pluggable Vector Index Backends
- Current semantic/hybrid retrieval computes cosine similarity in pure Python with zero dependencies.
- Planned improvement: expose an optional vector-index protocol so hosts with tens of thousands of records can plug in `sqlite-vec`, FAISS, or an external ANN store without changing `Memory`'s transactional revision or namespace guarantees.

## 3. Live-Model Conformance & Repair Benchmarks *(Shipped in `benchmarks/`)*
- Reproducible offline contradiction/staleness suite (`benchmarks/contradiction_benchmark.py`) and zero-dependency live conformance + single-retry repair runner (`benchmarks/live_conformance.py`) testing OpenAI, Gemini, and local Ollama models against `completion_response_schema()`. See [`benchmarks/README.md`](benchmarks/README.md) for results and commands.

## 4. Operational Guides & Multi-Process Benchmarks
- Document multi-process WAL throughput characteristics, backup/restore (`sqlite3.Connection.backup`), and optional SQLCipher encryption-at-rest integration patterns.
