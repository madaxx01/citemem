"""Versioned forward-only SQLite schema migrations."""

import sqlite3

from .exceptions import ValidationError

SCHEMA_VERSION = 6


def _migrate_v1(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS scopes (
            namespace TEXT PRIMARY KEY, checkpoint INTEGER NOT NULL DEFAULT 0,
            generation INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS sources (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            namespace TEXT NOT NULL, source_id TEXT NOT NULL,
            text TEXT NOT NULL, subject TEXT NOT NULL, origin TEXT NOT NULL,
            observed_at REAL NOT NULL,
            UNIQUE(namespace, source_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS revisions (
            namespace TEXT NOT NULL, subject TEXT NOT NULL, key TEXT NOT NULL,
            revision INTEGER NOT NULL, text TEXT NOT NULL,
            kind TEXT NOT NULL, status TEXT NOT NULL, observed_at REAL NOT NULL,
            evidence TEXT NOT NULL,
            PRIMARY KEY(namespace, subject, key, revision)
        )
    """)


def _migrate_v2(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS verifications (
            namespace TEXT NOT NULL, subject TEXT NOT NULL, key TEXT NOT NULL,
            revision INTEGER NOT NULL, verifier TEXT NOT NULL,
            reason TEXT NOT NULL, policy_reason TEXT NOT NULL,
            verified_at REAL NOT NULL,
            PRIMARY KEY(namespace, subject, key, revision)
        )
    """)


def _migrate_v3(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS derived_artifacts (
            namespace TEXT NOT NULL,
            kind TEXT NOT NULL,
            artifact_key TEXT NOT NULL,
            subject TEXT,
            version INTEGER NOT NULL,
            text TEXT NOT NULL,
            dependencies TEXT NOT NULL,
            source_checkpoint INTEGER NOT NULL,
            source_generation INTEGER NOT NULL,
            observed_at REAL NOT NULL,
            stale INTEGER NOT NULL DEFAULT 0,
            invalidated_reason TEXT,
            PRIMARY KEY(namespace, kind, artifact_key)
        )
    """)


def _migrate_v4(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS embeddings (
            namespace TEXT NOT NULL,
            subject TEXT NOT NULL,
            key TEXT NOT NULL,
            revision INTEGER NOT NULL,
            model_name TEXT NOT NULL,
            dimensions INTEGER NOT NULL,
            vector TEXT NOT NULL,
            PRIMARY KEY(namespace, subject, key, revision, model_name)
        )
    """)


def _migrate_v5(db):
    db.execute("CREATE INDEX IF NOT EXISTS idx_sources_ns_seq ON sources(namespace, seq)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_sources_ns_subject ON sources(namespace, subject)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_sources_ns_observed ON sources(namespace, observed_at)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_ns_model ON embeddings(namespace, model_name)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_artifacts_ns_stale ON derived_artifacts(namespace, stale)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_artifacts_ns_subject ON derived_artifacts(namespace, subject)")


def has_revisions_fts(db) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='revisions_fts'"
    ).fetchone()
    return row is not None


def rebuild_revisions_fts(db) -> None:
    if has_revisions_fts(db):
        db.execute("INSERT INTO revisions_fts(revisions_fts) VALUES('rebuild')")


def _migrate_v6(db):
    """Auto-detect SQLite FTS5 trigram support and add trigger-synced lexical prefilter."""
    try:
        db.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS revisions_fts USING fts5(
                namespace UNINDEXED,
                subject,
                key,
                text,
                content='revisions',
                content_rowid='rowid',
                tokenize='trigram'
            )
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS revisions_fts_ai AFTER INSERT ON revisions BEGIN
                INSERT INTO revisions_fts(rowid, namespace, subject, key, text)
                VALUES (new.rowid, new.namespace, new.subject, new.key, new.text);
            END
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS revisions_fts_ad AFTER DELETE ON revisions BEGIN
                INSERT INTO revisions_fts(revisions_fts, rowid, namespace, subject, key, text)
                VALUES ('delete', old.rowid, old.namespace, old.subject, old.key, old.text);
            END
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS revisions_fts_au AFTER UPDATE ON revisions BEGIN
                INSERT INTO revisions_fts(revisions_fts, rowid, namespace, subject, key, text)
                VALUES ('delete', old.rowid, old.namespace, old.subject, old.key, old.text);
                INSERT INTO revisions_fts(rowid, namespace, subject, key, text)
                VALUES (new.rowid, new.namespace, new.subject, new.key, new.text);
            END
        """)
        db.execute("INSERT INTO revisions_fts(revisions_fts) VALUES('rebuild')")
    except sqlite3.OperationalError:
        # SQLite build lacks FTS5 or trigram tokenizer; fall back transparently to full scan.
        db.execute("DROP TRIGGER IF EXISTS revisions_fts_ai")
        db.execute("DROP TRIGGER IF EXISTS revisions_fts_ad")
        db.execute("DROP TRIGGER IF EXISTS revisions_fts_au")
        db.execute("DROP TABLE IF EXISTS revisions_fts")


MIGRATIONS = (
    (1, _migrate_v1),
    (2, _migrate_v2),
    (3, _migrate_v3),
    (4, _migrate_v4),
    (5, _migrate_v5),
    (6, _migrate_v6),
)


def get_schema_version(db):
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def migrate(db):
    current = get_schema_version(db)
    if current > SCHEMA_VERSION:
        raise ValidationError(
            f"unsupported database schema version {current}; "
            f"library supports up to version {SCHEMA_VERSION}"
        )
    if current == SCHEMA_VERSION:
        return current
    db.execute("BEGIN IMMEDIATE")
    try:
        current = get_schema_version(db)
        if current > SCHEMA_VERSION:
            raise ValidationError(
                f"unsupported database schema version {current}; "
                f"library supports up to version {SCHEMA_VERSION}"
            )
        for target, fn in MIGRATIONS:
            if current < target:
                fn(db)
                db.execute(f"PRAGMA user_version = {target}")
                current = target
        db.commit()
        return current
    except BaseException:
        db.rollback()
        raise
