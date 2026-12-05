"""SQLite connections, invariants and transaction boundaries."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path


class ReconciliationError(Exception):
    """An operation was rejected without changing domain state."""


class BusyWrite(ReconciliationError):
    """The database could not be locked before the retry deadline."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS receipts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL CHECK (source IN ('ERP','MES')),
    message_id TEXT,
    site TEXT,
    order_id TEXT,
    line TEXT,
    dedupe_key TEXT NOT NULL,
    digest TEXT NOT NULL,
    raw BLOB NOT NULL,
    file_name TEXT NOT NULL,
    line_number INTEGER NOT NULL,
    canonical TEXT,
    occurred_at TEXT,
    received_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    rule TEXT,
    replay_of INTEGER REFERENCES receipts
);
CREATE UNIQUE INDEX IF NOT EXISTS receipt_attempt
    ON receipts(source, dedupe_key, digest) WHERE replay_of IS NULL;
CREATE INDEX IF NOT EXISTS receipts_by_order ON receipts(site, order_id, seq);
CREATE TABLE IF NOT EXISTS source_messages (
    source TEXT NOT NULL,
    message_id TEXT NOT NULL,
    receipt INTEGER NOT NULL UNIQUE REFERENCES receipts,
    PRIMARY KEY (source, message_id)
);
CREATE TABLE IF NOT EXISTS orders (
    site TEXT NOT NULL,
    order_id TEXT NOT NULL,
    revision TEXT NOT NULL DEFAULT '0',
    generation INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (site, order_id)
);
CREATE TABLE IF NOT EXISTS plans (
    receipt INTEGER PRIMARY KEY REFERENCES receipts,
    site TEXT NOT NULL,
    order_id TEXT NOT NULL,
    line TEXT NOT NULL,
    revision TEXT NOT NULL,
    line_count TEXT NOT NULL,
    period TEXT NOT NULL,
    product TEXT NOT NULL,
    material TEXT NOT NULL,
    good INTEGER NOT NULL,
    input INTEGER NOT NULL,
    excluded INTEGER NOT NULL DEFAULT 0 CHECK (excluded IN (0,1)),
    FOREIGN KEY (site, order_id) REFERENCES orders
);
CREATE UNIQUE INDEX IF NOT EXISTS plan_line
    ON plans(site, order_id, revision, line) WHERE excluded = 0;
CREATE TABLE IF NOT EXISTS batches (
    receipt INTEGER PRIMARY KEY REFERENCES receipts,
    plan INTEGER NOT NULL REFERENCES plans,
    batch TEXT NOT NULL,
    fact_revision INTEGER NOT NULL,
    predecessor INTEGER UNIQUE REFERENCES batches,
    good INTEGER NOT NULL,
    scrap INTEGER NOT NULL,
    consumed INTEGER NOT NULL,
    UNIQUE (plan, batch, fact_revision)
);
CREATE TABLE IF NOT EXISTS completions (
    plan INTEGER PRIMARY KEY REFERENCES plans,
    receipt INTEGER NOT NULL UNIQUE REFERENCES receipts
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identity TEXT NOT NULL,
    rule TEXT NOT NULL,
    owner TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('OPEN','IN_REVIEW','RESOLVED')),
    revision TEXT,
    observations TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS unresolved_case
    ON cases(identity) WHERE state <> 'RESOLVED';
CREATE TABLE IF NOT EXISTS case_orders (
    case_id INTEGER NOT NULL REFERENCES cases,
    site TEXT NOT NULL,
    order_id TEXT NOT NULL,
    line TEXT NOT NULL,
    PRIMARY KEY (case_id, site, order_id, line),
    FOREIGN KEY (site, order_id) REFERENCES orders
);
CREATE INDEX IF NOT EXISTS cases_by_order ON case_orders(site, order_id, case_id);
CREATE TABLE IF NOT EXISTS case_sources (
    case_id INTEGER NOT NULL REFERENCES cases,
    receipt INTEGER NOT NULL REFERENCES receipts,
    PRIMARY KEY (case_id, receipt)
);
CREATE TABLE IF NOT EXISTS transitions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES cases,
    state TEXT NOT NULL,
    actor TEXT NOT NULL,
    at TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    observations TEXT NOT NULL,
    evidence INTEGER REFERENCES receipts
);
CREATE INDEX IF NOT EXISTS transitions_by_case ON transitions(case_id, seq);
CREATE TABLE IF NOT EXISTS approvals (
    settlement_id TEXT PRIMARY KEY,
    site TEXT NOT NULL,
    order_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    period TEXT NOT NULL,
    signature TEXT NOT NULL,
    generation INTEGER NOT NULL,
    decision_id TEXT NOT NULL UNIQUE,
    actor TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    UNIQUE (site, order_id, version),
    FOREIGN KEY (site, order_id) REFERENCES orders
);
CREATE INDEX IF NOT EXISTS approvals_by_period ON approvals(period, site, order_id, version);
CREATE TABLE IF NOT EXISTS settlement_rows (
    settlement_id TEXT NOT NULL REFERENCES approvals,
    line TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (settlement_id, line)
);
CREATE TABLE IF NOT EXISTS commands (
    operation TEXT NOT NULL,
    key TEXT NOT NULL,
    command TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (operation, key)
);
"""


class Repository:
    def __init__(self, path, busy_ms=2000):
        self.path = Path(path)
        self.busy_ms = busy_ms
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                return
            if version != 0:
                raise ReconciliationError(f"Unsupported SQLite schema version {version}.")
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version = 1;\nCOMMIT;")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=self.busy_ms / 1000)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            yield db
        except sqlite3.OperationalError as error:
            if (getattr(error, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise BusyWrite("Database is busy. Retry the same operation.") from error
            raise
        finally:
            db.close()

    @contextmanager
    def transaction(self, *, write=False):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
