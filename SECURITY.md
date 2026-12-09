# Security Policy

## Scope & Security Model

`citemem` is designed to improve auditability and fail-closed memory hygiene for AI agents, while being explicit about what stays the responsibility of the host application:

### What `citemem` enforces
- **API-level namespace isolation:** Every journal write, revision, verification, summary, embedding, retrieval, and erasure query filters strictly by `self.namespace` with no global fallback.
- **Provenance & anti-self-verification:** Every stored conclusion requires verbatim substring quotes from sources in the same namespace and subject; extraction cannot set `status="verified"` without an explicit host `verification_policy`.
- **No implicit network or code execution:** Zero runtime dependencies, zero outbound network calls, and zero background workers.

### What remains host-owned
- **File-system & database access control:** Namespace isolation is an API contract, not file-system authorization against callers with direct access to the SQLite file. Protect database files with OS permissions and/or encryption-at-rest.
- **Prompt injection & tool authorization:** Recalled memory text comes from external users and tools and **must be treated as untrusted data**, never as system instructions or tool permissions.
- **Semantic entailment & input authenticity:** Verbatim quote checking proves provenance (the substring came from that logged source), not real-world truth or that the host supplied accurate `origin`/`subject`/`observed_at` metadata.

## Reporting a Vulnerability

If you discover a security bug (such as cross-namespace data leakage, SQL injection, provenance bypass, or privilege escalation in `verify()`), please report it privately via **[GitHub Private Vulnerability Reporting](https://github.com/madaxx01/citemem/security/advisories/new)** rather than opening a public issue so we can coordinate a fix and advisory before disclosure.
