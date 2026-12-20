"""
SQLite schema and data-access layer. WAL mode enabled for concurrent reads
during WebSocket pushes without blocking UDP writes.

All writes go through upsert/soft-delete so edits and deletes from N1MM
stay in sync with the local truth (§4 — treat ingest as upsert/delete stream).
"""

import sqlite3
import json
import logging
from contextlib import contextmanager
from typing import Optional
from pathlib import Path

from config import DB_PATH

log = logging.getLogger(__name__)


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


SCHEMA = """
CREATE TABLE IF NOT EXISTS contests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    contest_type    TEXT NOT NULL,
    year            INTEGER NOT NULL,
    location        TEXT,
    status          TEXT NOT NULL DEFAULT 'draft'  -- draft / live / complete
        CHECK(status IN ('draft','live','complete')),
    started_at      TEXT,    -- when capture was armed (UTC ISO)
    completed_at    TEXT,    -- when capture was closed (UTC ISO)
    start_utc       TEXT,    -- scheduled contest window start
    end_utc         TEXT,    -- scheduled contest window end
    station_callsign TEXT,
    category        TEXT,
    notes           TEXT,
    participating   INTEGER NOT NULL DEFAULT 0,  -- 1 = GCCC is operating this one (red pill on public calendar)
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS contacts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    contest_id      INTEGER NOT NULL REFERENCES contests(id),
    n1mm_id         TEXT NOT NULL,
    operator        TEXT,
    call            TEXT,
    band            TEXT,
    mode            TEXT,
    rx_freq         TEXT,
    tx_freq         TEXT,
    points          INTEGER DEFAULT 0,
    station_name    TEXT,
    radio_nr        INTEGER,
    is_original     INTEGER DEFAULT 1,
    qso_utc         TEXT,
    is_mult1        INTEGER DEFAULT 0,
    is_mult2        INTEGER DEFAULT 0,
    is_mult3        INTEGER DEFAULT 0,
    is_run_qso      INTEGER,   -- NULL if packet doesn't carry it
    gridsquare      TEXT,
    deleted         INTEGER NOT NULL DEFAULT 0,
    created_utc     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_utc     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE(contest_id, n1mm_id)
);

CREATE TABLE IF NOT EXISTS score_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    contest_id      INTEGER NOT NULL REFERENCES contests(id),
    snapshot_utc    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    total_qsos      INTEGER,
    total_points    INTEGER,
    total_mults     INTEGER,
    score           INTEGER,
    band_breakdown  TEXT,  -- JSON: {"20m": {"qsos": 42, ...}, ...}
    bonus_points    INTEGER DEFAULT 0,
    bonus_breakdown TEXT   -- JSON: [{"label": "...", "points": N}, ...]
);

CREATE TABLE IF NOT EXISTS stations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    contest_id      INTEGER NOT NULL REFERENCES contests(id),
    position_label  TEXT NOT NULL,
    station_name    TEXT NOT NULL,   -- maps to NetBiosName from packets
    UNIQUE(contest_id, station_name)
);

CREATE TABLE IF NOT EXISTS config_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    contest_id      INTEGER NOT NULL REFERENCES contests(id),
    station_id      INTEGER REFERENCES stations(id),
    effective_utc   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    rig             TEXT,
    antenna         TEXT,
    bands           TEXT,   -- comma-separated
    note            TEXT
);

CREATE TABLE IF NOT EXISTS mirror_queue (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    operation       TEXT NOT NULL,  -- upsert_contact / delete_contact / upsert_score / upsert_contest
    payload         TEXT NOT NULL,  -- JSON
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_contacts_contest ON contacts(contest_id);
CREATE INDEX IF NOT EXISTS idx_contacts_band ON contacts(contest_id, band);
CREATE INDEX IF NOT EXISTS idx_contacts_operator ON contacts(contest_id, operator);
CREATE INDEX IF NOT EXISTS idx_contacts_time ON contacts(contest_id, qso_utc);
CREATE INDEX IF NOT EXISTS idx_contacts_station ON contacts(contest_id, station_name);
CREATE INDEX IF NOT EXISTS idx_score_contest ON score_snapshots(contest_id, snapshot_utc);

CREATE TABLE IF NOT EXISTS imported_log_scores (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    contest_id    INTEGER NOT NULL REFERENCES contests(id),
    operator      TEXT NOT NULL,
    claimed_score INTEGER NOT NULL,
    imported_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE(contest_id, operator)
);

-- Non-contest events (club meetings, Field Day gatherings, dinners). These only
-- ever push to the public Google Calendar — never captured, never mirrored to
-- Supabase. participating=1 features them on the home page (red pill), same
-- signal as a participating contest.
CREATE TABLE IF NOT EXISTS calendar_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    start_utc     TEXT,
    end_utc       TEXT,
    location      TEXT,
    notes         TEXT,
    participating INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
"""


def _migrate_add_column(conn, table, column, col_type):
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")
        log.info("Migration: added %s.%s", table, column)


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate_add_column(conn, "contacts", "gridsquare", "TEXT")
    _migrate_add_column(conn, "contests", "participating", "INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    log.info("Database schema initialized at %s", DB_PATH)


# ── Contests ───────────────────────────────────────────────────────────────

def get_live_contest(conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
    row = conn.execute(
        "SELECT * FROM contests WHERE status='live' LIMIT 1"
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT * FROM contests WHERE status='complete' ORDER BY end_utc DESC LIMIT 1"
        ).fetchone()
    return row


def get_contest(conn: sqlite3.Connection, contest_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM contests WHERE id=?", (contest_id,)).fetchone()


def list_contests(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM contests ORDER BY created_at DESC"
    ).fetchall()


# Columns the Supabase `contests` table has (schema/supabase.sql).
_CONTEST_MIRROR_COLS = (
    "id", "name", "contest_type", "year", "location", "status",
    "started_at", "completed_at", "start_utc", "end_utc",
    "station_callsign", "category", "notes", "created_at",
)


def _enqueue_contest_mirror(conn: sqlite3.Connection, contest_id: int) -> None:
    """Queue the contest row for Supabase. Contacts and score snapshots
    reference contests(id) there, so if the contest itself never gets
    mirrored every row for it fails the foreign key (23503)."""
    row = conn.execute("SELECT * FROM contests WHERE id=?", (contest_id,)).fetchone()
    if row is None:
        return
    keys = row.keys()
    payload = {k: row[k] for k in _CONTEST_MIRROR_COLS if k in keys}
    enqueue_mirror(conn, "upsert_contest", payload)


# Fields snapshotted for the Google Calendar push (see gcal.py).
_CONTEST_GCAL_COLS = (
    "name", "year", "location", "contest_type", "notes",
    "start_utc", "end_utc", "status", "participating",
)


def _enqueue_gcal_upsert(conn: sqlite3.Connection, contest_id: int) -> None:
    """Queue a Google Calendar upsert for this contest. Rides the same
    mirror_queue as the Supabase mirror; the drain worker (mirror.py) routes
    gcal_* ops to gcal.push. A no-op if the contest row is gone."""
    row = conn.execute("SELECT * FROM contests WHERE id=?", (contest_id,)).fetchone()
    if row is None:
        return
    keys = row.keys()
    payload = {"contest_id": contest_id}
    payload.update({k: row[k] for k in _CONTEST_GCAL_COLS if k in keys})
    enqueue_mirror(conn, "gcal_upsert", payload)


def create_contest(conn: sqlite3.Connection, **fields) -> int:
    cols = ", ".join(fields.keys())
    placeholders = ", ".join("?" * len(fields))
    cur = conn.execute(
        f"INSERT INTO contests ({cols}) VALUES ({placeholders})",
        list(fields.values()),
    )
    _enqueue_contest_mirror(conn, cur.lastrowid)
    _enqueue_gcal_upsert(conn, cur.lastrowid)
    conn.commit()
    return cur.lastrowid


def update_contest(conn: sqlite3.Connection, contest_id: int, **fields) -> None:
    if not fields:
        return
    sets = [f"{k}=?" for k in fields]
    vals = list(fields.values()) + [contest_id]
    conn.execute(f"UPDATE contests SET {', '.join(sets)} WHERE id=?", vals)
    _enqueue_contest_mirror(conn, contest_id)
    _enqueue_gcal_upsert(conn, contest_id)
    conn.commit()


def delete_contest(conn: sqlite3.Connection, contest_id: int) -> None:
    # Drop any still-pending mirror upserts for this contest first, so a stale
    # upsert can't re-create it in Supabase/the calendar after we delete it.
    conn.execute(
        """
        DELETE FROM mirror_queue
        WHERE (operation IN ('upsert_contact','delete_contact','upsert_score','gcal_upsert')
               AND json_extract(payload, '$.contest_id') = ?)
           OR (operation = 'upsert_contest' AND json_extract(payload, '$.id') = ?)
        """,
        (contest_id, contest_id),
    )
    # Propagate the delete everywhere: public calendar + Supabase mirror.
    enqueue_mirror(conn, "gcal_delete", {"contest_id": contest_id})
    enqueue_mirror(conn, "delete_contest", {"contest_id": contest_id})
    # Delete local rows (related rows first for foreign keys)
    conn.execute("DELETE FROM config_events WHERE contest_id=?", (contest_id,))
    conn.execute("DELETE FROM stations WHERE contest_id=?", (contest_id,))
    conn.execute("DELETE FROM contacts WHERE contest_id=?", (contest_id,))
    conn.execute("DELETE FROM score_snapshots WHERE contest_id=?", (contest_id,))
    conn.execute("DELETE FROM imported_log_scores WHERE contest_id=?", (contest_id,))
    conn.execute("DELETE FROM contests WHERE id=?", (contest_id,))
    conn.commit()


def set_contest_status(conn: sqlite3.Connection, contest_id: int, status: str, **extra) -> None:
    sets = ["status=?"]
    vals = [status]
    if status == "live":
        sets.append("started_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')")
    elif status == "complete":
        sets.append("completed_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')")
    for k, v in extra.items():
        sets.append(f"{k}=?")
        vals.append(v)
    vals.append(contest_id)
    conn.execute(f"UPDATE contests SET {', '.join(sets)} WHERE id=?", vals)
    _enqueue_contest_mirror(conn, contest_id)
    conn.commit()


# ── Calendar events (non-contest) ────────────────────────────────────────────

# Fields snapshotted for the Google Calendar push (see gcal.py _build_event_body).
_EVENT_GCAL_COLS = ("title", "start_utc", "end_utc", "location", "notes", "participating")


def _enqueue_event_gcal_upsert(conn: sqlite3.Connection, event_id: int) -> None:
    row = conn.execute("SELECT * FROM calendar_events WHERE id=?", (event_id,)).fetchone()
    if row is None:
        return
    keys = row.keys()
    payload = {"event_id": event_id}
    payload.update({k: row[k] for k in _EVENT_GCAL_COLS if k in keys})
    enqueue_mirror(conn, "gcal_event_upsert", payload)


def list_events(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM calendar_events ORDER BY start_utc").fetchall()


def get_event(conn: sqlite3.Connection, event_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM calendar_events WHERE id=?", (event_id,)).fetchone()


def create_event(conn: sqlite3.Connection, **fields) -> int:
    cols = ", ".join(fields.keys())
    placeholders = ", ".join("?" * len(fields))
    cur = conn.execute(
        f"INSERT INTO calendar_events ({cols}) VALUES ({placeholders})",
        list(fields.values()),
    )
    _enqueue_event_gcal_upsert(conn, cur.lastrowid)
    conn.commit()
    return cur.lastrowid


def update_event(conn: sqlite3.Connection, event_id: int, **fields) -> None:
    if not fields:
        return
    sets = [f"{k}=?" for k in fields]
    vals = list(fields.values()) + [event_id]
    conn.execute(f"UPDATE calendar_events SET {', '.join(sets)} WHERE id=?", vals)
    _enqueue_event_gcal_upsert(conn, event_id)
    conn.commit()


def delete_event(conn: sqlite3.Connection, event_id: int) -> None:
    # Drop any still-pending upsert so it can't re-create the event after delete.
    conn.execute(
        "DELETE FROM mirror_queue WHERE operation='gcal_event_upsert' "
        "AND json_extract(payload, '$.event_id') = ?",
        (event_id,),
    )
    enqueue_mirror(conn, "gcal_event_delete", {"event_id": event_id})
    conn.execute("DELETE FROM calendar_events WHERE id=?", (event_id,))
    conn.commit()


# ── Contacts ───────────────────────────────────────────────────────────────

def upsert_contact(conn: sqlite3.Connection, contest_id: int, data: dict) -> None:
    conn.execute("""
        INSERT INTO contacts
            (contest_id, n1mm_id, operator, call, band, mode, rx_freq, tx_freq,
             points, station_name, radio_nr, is_original, qso_utc,
             is_mult1, is_mult2, is_mult3, is_run_qso, gridsquare, deleted, updated_utc)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        ON CONFLICT(contest_id, n1mm_id) DO UPDATE SET
            operator=excluded.operator,
            call=excluded.call,
            band=excluded.band,
            mode=excluded.mode,
            rx_freq=excluded.rx_freq,
            tx_freq=excluded.tx_freq,
            points=excluded.points,
            station_name=excluded.station_name,
            radio_nr=excluded.radio_nr,
            is_original=excluded.is_original,
            qso_utc=excluded.qso_utc,
            is_mult1=excluded.is_mult1,
            is_mult2=excluded.is_mult2,
            is_mult3=excluded.is_mult3,
            is_run_qso=excluded.is_run_qso,
            gridsquare=excluded.gridsquare,
            deleted=0,
            updated_utc=strftime('%Y-%m-%dT%H:%M:%SZ','now')
    """, (
        contest_id,
        data.get("n1mm_id"),
        data.get("operator"),
        data.get("call"),
        data.get("band"),
        data.get("mode"),
        data.get("rx_freq"),
        data.get("tx_freq"),
        data.get("points", 0),
        data.get("station_name"),
        data.get("radio_nr"),
        data.get("is_original", 1),
        data.get("qso_utc"),
        data.get("is_mult1", 0),
        data.get("is_mult2", 0),
        data.get("is_mult3", 0),
        data.get("is_run_qso"),
        data.get("gridsquare"),
    ))


def soft_delete_contact(conn: sqlite3.Connection, contest_id: int, n1mm_id: str) -> None:
    conn.execute("""
        UPDATE contacts SET deleted=1, updated_utc=strftime('%Y-%m-%dT%H:%M:%SZ','now')
        WHERE contest_id=? AND n1mm_id=?
    """, (contest_id, n1mm_id))


# ── Stats queries ──────────────────────────────────────────────────────────

def get_live_stats(conn: sqlite3.Connection, contest_id: int) -> dict:
    """Aggregate live stats from contacts table for dashboard."""
    base = "FROM contacts WHERE contest_id=? AND deleted=0"

    total = conn.execute(f"SELECT COUNT(*) as n {base}", (contest_id,)).fetchone()["n"]

    bands = conn.execute(f"""
        SELECT UPPER(band) as band, COUNT(*) as qsos, SUM(points) as pts
        {base} GROUP BY UPPER(band) ORDER BY UPPER(band)
    """, (contest_id,)).fetchall()

    operators = conn.execute(f"""
        SELECT operator, COUNT(*) as qsos,
               GROUP_CONCAT(DISTINCT band) as bands_active
        {base} AND operator IS NOT NULL
        GROUP BY operator ORDER BY qsos DESC
    """, (contest_id,)).fetchall()

    stations = conn.execute(f"""
        SELECT operator as station_name, NULL as radio_nr, COUNT(*) as qsos,
               MAX(qso_utc) as last_qso,
               MAX(band) as last_band,
               MAX(mode) as last_mode
        {base} AND operator IS NOT NULL
        GROUP BY operator ORDER BY qsos DESC
    """, (contest_id,)).fetchall()

    # Per-operator per-band
    op_band = conn.execute(f"""
        SELECT operator, band, COUNT(*) as qsos
        {base} AND operator IS NOT NULL
        GROUP BY operator, band
    """, (contest_id,)).fetchall()

    # Rate: QSOs in last 60 minutes and last 10 QSOs time span
    rate_1h = conn.execute(f"""
        SELECT COUNT(*) as n {base}
        AND qso_utc >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 hour')
    """, (contest_id,)).fetchone()["n"]

    recent = conn.execute(f"""
        SELECT call, operator, band, mode, qso_utc
        {base} ORDER BY qso_utc DESC LIMIT 20
    """, (contest_id,)).fetchall()

    # Mode distribution
    modes = conn.execute(f"""
        SELECT mode, COUNT(*) as qsos
        {base} AND mode IS NOT NULL AND mode != ''
        GROUP BY mode ORDER BY qsos DESC
    """, (contest_id,)).fetchall()

    # QSOs per UTC hour (last 24 hours, for rate chart)
    hourly = conn.execute(f"""
        SELECT strftime('%H', qso_utc) as hour, COUNT(*) as qsos
        {base}
        AND qso_utc >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-24 hours')
        GROUP BY hour ORDER BY hour
    """, (contest_id,)).fetchall()

    return {
        "total_qsos": total,
        "rate_1h":    rate_1h,
        "bands":      [dict(r) for r in bands],
        "operators":  [dict(r) for r in operators],
        "stations":   [dict(r) for r in stations],
        "op_band":    [dict(r) for r in op_band],
        "recent":     [dict(r) for r in recent],
        "modes":      [dict(r) for r in modes],
        "hourly":     [dict(r) for r in hourly],
    }


# ── Score snapshots ────────────────────────────────────────────────────────

def upsert_score_snapshot(conn: sqlite3.Connection, contest_id: int, data: dict) -> None:
    conn.execute("""
        INSERT INTO score_snapshots
            (contest_id, total_qsos, total_points, total_mults, score, band_breakdown)
        VALUES (?,?,?,?,?,?)
    """, (
        contest_id,
        data.get("total_qsos"),
        data.get("total_points"),
        data.get("total_mults"),
        data.get("score"),
        json.dumps(data.get("band_breakdown", {})),
    ))


def get_latest_score(conn: sqlite3.Connection, contest_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("""
        SELECT * FROM score_snapshots WHERE contest_id=?
        ORDER BY snapshot_utc DESC LIMIT 1
    """, (contest_id,)).fetchone()


# ── Stations & config ──────────────────────────────────────────────────────

def upsert_station(conn: sqlite3.Connection, contest_id: int,
                   station_name: str, position_label: str) -> int:
    conn.execute("""
        INSERT INTO stations (contest_id, station_name, position_label)
        VALUES (?,?,?)
        ON CONFLICT(contest_id, station_name) DO UPDATE SET position_label=excluded.position_label
    """, (contest_id, station_name, position_label))
    row = conn.execute(
        "SELECT id FROM stations WHERE contest_id=? AND station_name=?",
        (contest_id, station_name)
    ).fetchone()
    return row["id"]


def add_config_event(conn: sqlite3.Connection, contest_id: int,
                     station_id: Optional[int], **fields) -> None:
    cols = ["contest_id", "station_id"] + list(fields.keys())
    vals = [contest_id, station_id] + list(fields.values())
    placeholders = ", ".join("?" * len(vals))
    conn.execute(
        f"INSERT INTO config_events ({', '.join(cols)}) VALUES ({placeholders})",
        vals,
    )


def get_station_configs(conn: sqlite3.Connection, contest_id: int) -> list[sqlite3.Row]:
    return conn.execute("""
        SELECT ce.*, s.position_label, s.station_name
        FROM config_events ce
        JOIN stations s ON s.id = ce.station_id
        WHERE ce.contest_id=? ORDER BY ce.effective_utc
    """, (contest_id,)).fetchall()


# ── Mirror queue ───────────────────────────────────────────────────────────

def enqueue_mirror(conn: sqlite3.Connection, operation: str, payload: dict) -> None:
    conn.execute(
        "INSERT INTO mirror_queue (operation, payload) VALUES (?,?)",
        (operation, json.dumps(payload)),
    )


def get_pending_mirror(conn: sqlite3.Connection, limit: int = 50) -> list[sqlite3.Row]:
    # Fewest attempts first: rows that keep failing sink to the back instead
    # of blocking new ones. Ordering by id alone let 100+ permanently failing
    # rows (contests that never reached Supabase) starve every newer row.
    return conn.execute(
        "SELECT * FROM mirror_queue ORDER BY attempts, id LIMIT ?", (limit,)
    ).fetchall()


def ack_mirror(conn: sqlite3.Connection, row_id: int) -> None:
    conn.execute("DELETE FROM mirror_queue WHERE id=?", (row_id,))


def fail_mirror(conn: sqlite3.Connection, row_id: int, error: str) -> None:
    conn.execute("""
        UPDATE mirror_queue SET attempts=attempts+1, last_error=? WHERE id=?
    """, (error, row_id))
