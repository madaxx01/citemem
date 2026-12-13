# citemem MCP Server (`citemem-mcp`)

Give **Claude Desktop, Cursor, Antigravity, Codex, Cline, Windsurf**, or any Model Context Protocol (MCP) client **local SQLite memory with mandatory verbatim quotes, append-only revision history, verification policies, and automatic stale-profile invalidation** — with **zero runtime dependencies** beyond Python ≥ 3.11.

## Quick Setup (Zero Config with `uvx`)

Add this to your MCP client configuration (Claude Desktop `claude_desktop_config.json`, Cursor `.cursor/mcp.json`, or Antigravity MCP config):

```json
{
  "mcpServers": {
    "citemem": {
      "command": "uvx",
      "args": [
        "--from",
        "citemem",
        "citemem-mcp",
        "--db",
        "~/.citemem/memory.db",
        "--namespace",
        "default"
      ]
    }
  }
}
```

Or install globally with `pip install citemem` and use `"command": "citemem-mcp"` directly.

### CLI Flags & Environment Variables

| Flag | Env Var | Default | Description |
|---|---|---|---|
| `--db` | `CITEMEM_DB` | `~/.citemem/memory.db` | Local SQLite file path (parent directories created automatically) |
| `--namespace` | `CITEMEM_NAMESPACE` | `default` | Isolated namespace scope inside the SQLite file |
| `--read-only` | — | off | Expose only read-only retrieval, history, context, artifacts, and status tools |
| `--no-wal` | — | off | Disable SQLite WAL mode (enabled by default for concurrent clients) |
| `--busy-timeout-ms` | — | `5000` | SQLite lock wait timeout in milliseconds |

## Available MCP Tools

| Tool | Mode | What it does |
|---|---|---|
| `citemem_remember` | Write | Ingests a raw source observation and stores a quote-backed revision in one step (enforces verbatim `quote` substring and `text == quote` for asserted facts). |
| `citemem_ingest` | Write | Appends an immutable source observation (`user`, `tool`, `agent`, or `persona`) to the journal. |
| `citemem_revise` | Write | Creates an append-only update or refutation citing ingested sources; atomically marks dependent derived artifacts `stale=True`. |
| `citemem_verify` | Write | Promotes an asserted fact to `verified` with verifier + reason audit metadata (cannot be downgraded back to `asserted`). |
| `citemem_retrieve` | Read | Searches current memories using auto-detected SQLite FTS5 trigram prefiltering; querying an outdated superseded term resolves to the current conclusion. |
| `citemem_history` | Read | Returns the full append-only revision timeline (`superseded` flags, quotes, source IDs, verification metadata). |
| `citemem_context` | Read | Renders a strictly budgeted prompt block with exact char `count`, `omitted`, `stale_artifacts`, and `degraded` flags. |
| `citemem_artifacts` | Read | Lists derived summaries/profiles and their `stale` invalidation state. |
| `citemem_status` | Read | Reports namespace diagnostics (`schema_version`, `fts5_enabled`, `checkpoint`, record/source counts). |
| `citemem_erase_subject` | Write | Permanently erases all data for a subject (GDPR right-to-erasure; requires `confirm: true`). |

## Why `citemem-mcp` vs. Flat JSON / Vector Memory MCPs?

- **No silent hallucinations:** If a model tries to store a fabricated quote that isn't a verbatim substring of the source text, `citemem-mcp` returns `isError: true` with the exact `ValidationError`, letting the client self-correct instead of corrupting memory.
- **No stale contradictions:** Searching an old term (e.g., `"Seattle"` after moving to `"Portland"`) returns only the current revision while preserving the full audit trail in `citemem_history`.
- **Zero dependencies, instant startup:** Pure Python stdlib JSON-RPC 2.0 over stdio + `sqlite3` — no Docker, no vector DB server, no heavy SDK tree.
