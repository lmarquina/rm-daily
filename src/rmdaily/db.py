"""Canonical SQLite store. Versioned via PRAGMA user_version migrations."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE workspace (
      id TEXT PRIMARY KEY, display_name TEXT, local_root TEXT, rm_folder_template TEXT,
      consumer_binding TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE source_binding (
      id TEXT NOT NULL, workspace_id TEXT NOT NULL, provider TEXT NOT NULL, route TEXT NOT NULL,
      account_label TEXT, enabled INTEGER NOT NULL, params_json TEXT, PRIMARY KEY (workspace_id, id)
    );
    -- One row per retrieval attempt of a source for a window: distinguishes unavailable vs empty.
    CREATE TABLE source_fetch (
      id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, run_id TEXT, source_id TEXT NOT NULL,
      provider TEXT NOT NULL, window_start TEXT, window_end TEXT, as_of TEXT NOT NULL,
      status TEXT NOT NULL CHECK (status IN ('ok','empty','unavailable','error','skipped')),
      detail TEXT, coverage_json TEXT, record_count INTEGER DEFAULT 0, fetched_at TEXT NOT NULL
    );
    CREATE TABLE source_record (
      id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, fetch_id TEXT NOT NULL REFERENCES source_fetch(id),
      provider TEXT NOT NULL, item_id TEXT NOT NULL, kind TEXT, title TEXT,
      starts_at TEXT, ends_at TEXT, occurred_at TEXT, source_uri TEXT,
      excerpt TEXT, data_json TEXT, content_hash TEXT NOT NULL, retrieved_at TEXT NOT NULL,
      UNIQUE (workspace_id, provider, item_id, content_hash)
    );
    CREATE TABLE artifact (
      id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, type TEXT NOT NULL, local_date TEXT NOT NULL,
      revision INTEGER NOT NULL, run_id TEXT, as_of TEXT NOT NULL, template_version TEXT NOT NULL,
      schema_version INTEGER NOT NULL, profile TEXT NOT NULL,
      plan_json TEXT, content_json TEXT, source_snapshot_json TEXT,
      pdf_path TEXT, pdf_sha256 TEXT, manifest_path TEXT,
      state TEXT NOT NULL CHECK (state IN ('composed','rendered','published','superseded','failed')),
      rm_doc_id TEXT, rm_folder TEXT, rm_visible_name TEXT, published_at TEXT, device_confirmed_at TEXT,
      created_at TEXT NOT NULL,
      UNIQUE (workspace_id, type, local_date, revision)
    );
    CREATE TABLE page (
      id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL REFERENCES artifact(id), page_index INTEGER NOT NULL,
      page_key TEXT NOT NULL, layout_json TEXT, rm_page_id TEXT,
      UNIQUE (artifact_id, page_index)
    );
    CREATE TABLE field (
      id TEXT PRIMARY KEY, page_id TEXT NOT NULL REFERENCES page(id), artifact_id TEXT NOT NULL,
      prompt_id TEXT NOT NULL, label TEXT, input_type TEXT NOT NULL,
      bbox_json TEXT NOT NULL, refs_json TEXT, UNIQUE (artifact_id, prompt_id)
    );
    -- Each fetched cloud revision of a page's ink.
    CREATE TABLE page_revision (
      id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, rm_doc_id TEXT NOT NULL, rm_page_id TEXT NOT NULL,
      page_index INTEGER, ink_hash TEXT NOT NULL, doc_hash TEXT, first_seen_at TEXT NOT NULL,
      stable_at TEXT, raw_path TEXT, image_path TEXT, ink_stroke_count INTEGER,
      state TEXT NOT NULL CHECK (state IN ('seen','stable','extracted','failed','superseded')),
      UNIQUE (rm_doc_id, rm_page_id, ink_hash)
    );
    CREATE TABLE observation (
      id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, page_revision_id TEXT NOT NULL REFERENCES page_revision(id),
      prompt_id TEXT NOT NULL, state TEXT NOT NULL
        CHECK (state IN ('answered','blank','erased','unchecked','checked','unreadable','unknown')),
      transcription TEXT, value_json TEXT, diagram_json TEXT, uncertain_spans_json TEXT,
      needs_review INTEGER NOT NULL DEFAULT 0, review_reason TEXT,
      superseded_by TEXT, created_at TEXT NOT NULL, extractor TEXT
    );
    CREATE TABLE correction (
      id TEXT PRIMARY KEY, observation_id TEXT NOT NULL REFERENCES observation(id),
      page_revision_id TEXT NOT NULL, prompt_id TEXT NOT NULL,
      corrected_state TEXT, corrected_text TEXT, corrected_value_json TEXT, note TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE page_interpretation (
      id TEXT PRIMARY KEY, page_revision_id TEXT NOT NULL REFERENCES page_revision(id),
      full_transcription TEXT, extra_ink_json TEXT, synthesis TEXT, evidence_json TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE memory_item (
      id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
      kind TEXT NOT NULL CHECK (kind IN ('intention','task','decision','reflection','open_loop','concern','gratitude','learning','checkin','note')),
      local_date TEXT NOT NULL, text TEXT NOT NULL, status TEXT, origin TEXT NOT NULL CHECK (origin IN ('user_stated','model_interpretation')),
      semantic_key TEXT NOT NULL, observation_id TEXT, source_refs_json TEXT,
      superseded_by TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE run (
      id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, kind TEXT NOT NULL, idempotency_key TEXT,
      profile TEXT NOT NULL, trigger TEXT, as_of TEXT, started_at TEXT NOT NULL, finished_at TEXT,
      status TEXT NOT NULL CHECK (status IN ('running','ok','partial','failed','skipped')),
      checkpoint TEXT, attempts INTEGER DEFAULT 1, error TEXT, usage_json TEXT, log_json TEXT
    );
    CREATE UNIQUE INDEX run_idem ON run(idempotency_key) WHERE idempotency_key IS NOT NULL AND status IN ('ok','running');
    CREATE TABLE change_event (
      id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, rm_doc_id TEXT, kind TEXT NOT NULL,
      detail_json TEXT, observed_at TEXT NOT NULL, processed_run_id TEXT
    );
    CREATE TABLE cursor (workspace_id TEXT NOT NULL, name TEXT NOT NULL, value TEXT, updated_at TEXT, PRIMARY KEY (workspace_id, name));
    CREATE TABLE lock (name TEXT PRIMARY KEY, owner TEXT NOT NULL, pid INTEGER, acquired_at TEXT NOT NULL, expires_at TEXT NOT NULL);
    CREATE TABLE retention (path TEXT PRIMARY KEY, kind TEXT, created_at TEXT, policy TEXT DEFAULT 'keep', expires_at TEXT);
    """,
    # v2: retry/backoff + latency bookkeeping for page revisions
    """
    ALTER TABLE page_revision ADD COLUMN attempts INTEGER DEFAULT 0;
    ALTER TABLE page_revision ADD COLUMN last_error TEXT;
    ALTER TABLE page_revision ADD COLUMN next_attempt_at TEXT;
    ALTER TABLE page_revision ADD COLUMN cloud_modified_at TEXT;
    ALTER TABLE page_revision ADD COLUMN extracted_at TEXT;
    ALTER TABLE page_revision ADD COLUMN extraction_path TEXT;
    ALTER TABLE page_revision ADD COLUMN page_key TEXT;
    """,
    # v3: queue + cache for the todo_propose reasoning step (handwritten write-in lines -> to-do items)
    """
    CREATE TABLE todo_proposal (
      page_revision_id TEXT NOT NULL, prompt_id TEXT NOT NULL, prompt_version TEXT NOT NULL,
      artifact_id TEXT NOT NULL, area_id TEXT NOT NULL, lines_json TEXT NOT NULL, planned_for TEXT NOT NULL,
      status TEXT NOT NULL CHECK (status IN ('pending','done','failed')), attempts INTEGER DEFAULT 0,
      next_attempt_at TEXT, output_json TEXT, error TEXT, created_at TEXT NOT NULL, done_at TEXT,
      PRIMARY KEY (page_revision_id, prompt_id, prompt_version)
    )
    """
]


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    migrate(con)
    return con


def migrate(con: sqlite3.Connection) -> int:
    v = con.execute("PRAGMA user_version").fetchone()[0]
    for i in range(v, len(MIGRATIONS)):
        con.execute("BEGIN")
        for stmt in [s for s in MIGRATIONS[i].split(";") if s.strip()]:
            con.execute(stmt)
        con.execute(f"PRAGMA user_version={i + 1}")
        con.execute("COMMIT")
    return len(MIGRATIONS)


@contextmanager
def tx(con: sqlite3.Connection):
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def insert(con: sqlite3.Connection, table: str, row: dict) -> None:
    cols = ",".join(row)
    q = ",".join("?" for _ in row)
    con.execute(f"INSERT INTO {table} ({cols}) VALUES ({q})", [_ser(v) for v in row.values()])


def update(con: sqlite3.Connection, table: str, key: str, key_val, row: dict) -> None:
    sets = ",".join(f"{k}=?" for k in row)
    con.execute(f"UPDATE {table} SET {sets} WHERE {key}=?", [*[_ser(v) for v in row.values()], key_val])


def _ser(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    if isinstance(v, Path):
        return str(v)
    return v


class Lock:
    """Cross-process lock row with expiry. Prevents concurrent generate/ingest corrupting state."""

    def __init__(self, con: sqlite3.Connection, name: str, ttl_seconds: int = 1800):
        self.con, self.name, self.ttl = con, name, ttl_seconds
        self.owner = new_id("lk")

    def __enter__(self):
        from datetime import timedelta

        now = datetime.now(timezone.utc)
        with tx(self.con):
            row = self.con.execute("SELECT * FROM lock WHERE name=?", (self.name,)).fetchone()
            if row:
                alive = _pid_alive(row["pid"])
                if datetime.fromisoformat(row["expires_at"]) > now and alive:
                    raise LockBusy(f"lock {self.name} held by pid {row['pid']} since {row['acquired_at']}")
                self.con.execute("DELETE FROM lock WHERE name=?", (self.name,))
            insert(self.con, "lock", {"name": self.name, "owner": self.owner, "pid": os.getpid(),
                                       "acquired_at": now.isoformat(), "expires_at": (now + timedelta(seconds=self.ttl)).isoformat()})
        return self

    def __exit__(self, *exc):
        self.con.execute("DELETE FROM lock WHERE name=? AND owner=?", (self.name, self.owner))


class LockBusy(RuntimeError):
    pass


def _pid_alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
