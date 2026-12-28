"""Save scans in SQLite, a database kept in one file.

Each call opens its own connection, because the web server and the scan run in
different threads.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS repositories (
    id    INTEGER PRIMARY KEY,
    url   TEXT NOT NULL UNIQUE COLLATE NOCASE,  -- GitHub ignores upper and lower case
    owner TEXT NOT NULL,
    name  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scans (
    id              INTEGER PRIMARY KEY,
    repository_id   INTEGER NOT NULL REFERENCES repositories(id),
    status          TEXT NOT NULL DEFAULT 'waiting'
                    CHECK (status IN ('waiting', 'running', 'done', 'failed')),
    step            TEXT,              -- the step now running, or the one that failed
    error           TEXT,
    model           TEXT NOT NULL,     -- 'readable' or 'codebert'
    model_version   TEXT,              -- identifies the exact model file
    version_scanned TEXT,              -- id of the newest commit at the time
    commits_in_history INTEGER,
    warnings        TEXT NOT NULL DEFAULT '[]',
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS scans_by_repository ON scans(repository_id);

-- The database itself refuses a second unfinished scan.
CREATE UNIQUE INDEX IF NOT EXISTS one_scan_at_a_time
    ON scans((1)) WHERE status IN ('waiting', 'running');

CREATE TABLE IF NOT EXISTS commits (
    id       INTEGER PRIMARY KEY,
    scan_id  INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,         -- 0 is the newest commit
    sha      TEXT NOT NULL,
    author   TEXT NOT NULL,
    date     TEXT NOT NULL,
    subject  TEXT NOT NULL,
    risk     REAL NOT NULL,
    level    TEXT NOT NULL CHECK (level IN ('low', 'medium', 'high')),
    features TEXT NOT NULL,            -- JSON: the 13 model inputs
    reasons  TEXT NOT NULL,            -- JSON: the top three reasons
    cautions TEXT NOT NULL,            -- JSON
    UNIQUE (scan_id, sha)
);

CREATE TABLE IF NOT EXISTS commit_files (
    commit_id     INTEGER NOT NULL REFERENCES commits(id) ON DELETE CASCADE,
    path          TEXT NOT NULL,
    lines_added   INTEGER NOT NULL,
    lines_deleted INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS files_by_commit ON commit_files(commit_id);
"""

JSON_COLUMNS = {"features", "reasons", "cautions", "warnings"}
SORT_ORDERS = {"newest": "position", "risk": "risk DESC, position"}


class ScanAlreadyRunning(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _to_dict(row: sqlite3.Row) -> dict:
    return {k: json.loads(row[k]) if k in JSON_COLUMNS else row[k] for k in row.keys()}


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")  # lets people read during a write
            db.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """One transaction: everything inside is saved together, or not at all."""
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def create_scan(self, url: str, owner: str, name: str, model: str) -> int:
        try:
            with self._connect() as db:
                db.execute(
                    "INSERT INTO repositories (url, owner, name) VALUES (?, ?, ?)"
                    " ON CONFLICT (url) DO NOTHING", (url, owner, name))
                repository = db.execute(
                    "SELECT id FROM repositories WHERE url = ?", (url,)).fetchone()["id"]
                return db.execute(
                    "INSERT INTO scans (repository_id, model, created_at) VALUES (?, ?, ?)",
                    (repository, model, _now())).lastrowid
        except sqlite3.IntegrityError as error:
            raise ScanAlreadyRunning from error

    def start_step(self, scan_id: int, step: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE scans SET status = 'running', step = ?,"
                " started_at = COALESCE(started_at, ?) WHERE id = ?", (step, _now(), scan_id))

    def fail_scan(self, scan_id: int, error: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE scans SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
                (error, _now(), scan_id))

    def fail_unfinished_scans(self, error: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE scans SET status = 'failed', error = ?, finished_at = ?"
                " WHERE status IN ('waiting', 'running')", (error, _now()))

    def finish_scan(self, scan_id: int, commits: list[dict], *, model_version: str,
                    version_scanned: str, commits_in_history: int, warnings: list[str]) -> None:
        """Save all results and mark the scan done, in one transaction."""
        with self._connect() as db:
            for position, c in enumerate(commits):
                commit_id = db.execute(
                    "INSERT INTO commits (scan_id, position, sha, author, date, subject, risk,"
                    " level, features, reasons, cautions) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (scan_id, position, c["commit"], c["author"], c["date"], c["subject"],
                     c["risk"], c["level"], json.dumps(c["features"]), json.dumps(c["reasons"]),
                     json.dumps(c["cautions"]))).lastrowid
                db.executemany(
                    "INSERT INTO commit_files VALUES (?, ?, ?, ?)",
                    [(commit_id, f["path"], f["lines_added"], f["lines_deleted"])
                     for f in c["files"]])
            db.execute(
                "UPDATE scans SET status = 'done', step = NULL, model_version = ?,"
                " version_scanned = ?, commits_in_history = ?, warnings = ?, finished_at = ?"
                " WHERE id = ?",
                (model_version, version_scanned, commits_in_history, json.dumps(warnings),
                 _now(), scan_id))

    def get_scan(self, scan_id: int) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT scans.*, url, owner, name FROM scans"
                " JOIN repositories ON repositories.id = repository_id WHERE scans.id = ?",
                (scan_id,)).fetchone()
            if row is None:
                return None
            levels = {"high": 0, "medium": 0, "low": 0}
            levels.update(db.execute(
                "SELECT level, COUNT(*) FROM commits WHERE scan_id = ? GROUP BY level",
                (scan_id,)).fetchall())
        return {**_to_dict(row), "levels": levels}

    def list_commits(self, scan_id: int, *, level: str | None, sort: str,
                     page: int, per_page: int) -> tuple[int, list[dict]]:
        """Return how many commits match, and the requested page of them."""
        where, values = "scan_id = ?", [scan_id]
        if level:
            where += " AND level = ?"
            values.append(level)
        with self._connect() as db:
            total = db.execute(f"SELECT COUNT(*) FROM commits WHERE {where}", values).fetchone()[0]
            rows = db.execute(
                "SELECT sha, author, date, subject, risk, level, reasons, cautions"
                f" FROM commits WHERE {where} ORDER BY {SORT_ORDERS[sort]} LIMIT ? OFFSET ?",
                [*values, per_page, (page - 1) * per_page]).fetchall()
        return total, [_to_dict(r) for r in rows]

    def get_commit(self, scan_id: int, sha: str) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM commits WHERE scan_id = ? AND sha = ?", (scan_id, sha)).fetchone()
            if row is None:
                return None
            files = db.execute(
                "SELECT path, lines_added, lines_deleted FROM commit_files"
                " WHERE commit_id = ? ORDER BY lines_added + lines_deleted DESC, path",
                (row["id"],)).fetchall()
        return {**_to_dict(row), "files": [dict(f) for f in files]}
