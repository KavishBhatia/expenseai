# expense_tracker_agent/trip_db.py
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from expense_tracker_agent.paths import resolve_db_path

TRIP_DB_PATH = resolve_db_path("TRIPS_DB_PATH", "trips.db")


@contextmanager
def _conn():
    conn = sqlite3.connect(TRIP_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()

def init_trip_db() -> None:
    with _conn() as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS trips (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                name       TEXT    NOT NULL,
                created_at TEXT    NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trip_expenses (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id     INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                amount      REAL    NOT NULL,
                merchant    TEXT,
                category    TEXT    NOT NULL,
                description TEXT,
                date        TEXT    NOT NULL
            );
        """)
        # Migration: soft delete (undo) for trips and trip expenses, like the main expenses.
        for table in ("trips", "trip_expenses"):
            columns = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
            if "deleted" not in columns:
                con.execute(f"ALTER TABLE {table} ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
        # Migration: the trip that Apple Pay expenses go to (at most one trip is active).
        columns = [r[1] for r in con.execute("PRAGMA table_info(trips)")]
        if "active" not in columns:
            con.execute("ALTER TABLE trips ADD COLUMN active INTEGER NOT NULL DEFAULT 0")


def create_trip(name: str) -> int:
    ts = datetime.now().isoformat()
    with _conn() as con:
        cur = con.execute(
            "INSERT INTO trips (name, created_at) VALUES (?, ?)", (name, ts)
        )
        return cur.lastrowid


def _row_to_trip(row) -> dict:
    return {
        "id": row[0], "name": row[1], "created_at": row[2],
        "start_date": row[3], "end_date": row[4],
        "total": row[5] or 0.0, "count": row[6] or 0,
    }


def fetch_trips() -> list[dict]:
    sql = """
        SELECT t.id, t.name, t.created_at,
               MIN(e.date) AS start_date, MAX(e.date) AS end_date,
               COALESCE(SUM(e.amount), 0.0) AS total,
               COUNT(e.id) AS count
        FROM trips t
        LEFT JOIN trip_expenses e ON e.trip_id = t.id AND e.deleted = 0
        WHERE t.deleted = 0
        GROUP BY t.id
        ORDER BY (MAX(e.date) IS NULL) ASC, MAX(e.date) DESC, t.created_at DESC
    """
    with _conn() as con:
        con.row_factory = sqlite3.Row
        rows = con.execute(sql).fetchall()
    return [_row_to_trip(r) for r in rows]


def fetch_trip(trip_id: int) -> dict | None:
    sql = """
        SELECT t.id, t.name, t.created_at,
               MIN(e.date) AS start_date, MAX(e.date) AS end_date,
               COALESCE(SUM(e.amount), 0.0) AS total,
               COUNT(e.id) AS count
        FROM trips t
        LEFT JOIN trip_expenses e ON e.trip_id = t.id AND e.deleted = 0
        WHERE t.id = ? AND t.deleted = 0
        GROUP BY t.id
    """
    with _conn() as con:
        con.row_factory = sqlite3.Row
        row = con.execute(sql, (trip_id,)).fetchone()
    return _row_to_trip(row) if row else None


def fetch_trip_expenses(trip_id: int) -> list[dict]:
    sql = """
        SELECT e.id, e.trip_id, e.amount, e.merchant, e.category, e.description, e.date
        FROM trip_expenses e
        JOIN trips t ON t.id = e.trip_id
        WHERE e.trip_id = ? AND e.deleted = 0 AND t.deleted = 0
        ORDER BY e.date ASC
    """
    with _conn() as con:
        con.row_factory = sqlite3.Row
        rows = con.execute(sql, (trip_id,)).fetchall()
    return [dict(r) for r in rows]


def insert_trip_expense(
    trip_id: int,
    amount: float,
    merchant: str | None,
    category: str,
    description: str | None,
    date: str,
) -> int:
    with _conn() as con:
        con.execute("PRAGMA foreign_keys = ON")
        cur = con.execute(
            """INSERT INTO trip_expenses
               (trip_id, amount, merchant, category, description, date)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (trip_id, amount, merchant, category, description, date),
        )
        return cur.lastrowid


def count_trip_expenses(trip_id: int, date: str, merchant: str | None, amount: float) -> int:
    """How many live expenses in the trip share this date, merchant (any letter case; none matches
    none, also for a legacy '') and amount (to the cent)."""
    with _conn() as con:
        row = con.execute(
            "SELECT COUNT(*) FROM trip_expenses WHERE trip_id=? AND date=? "
            "AND NULLIF(merchant, '') COLLATE NOCASE IS ? AND ROUND(amount, 2) = ? "
            "AND deleted = 0 AND trip_id IN (SELECT id FROM trips WHERE deleted = 0)",
            (trip_id, date, merchant or None, round(float(amount), 2)),
        ).fetchone()
    return row[0]


def trip_expense_exists(trip_id: int, date: str, merchant: str | None, amount: float,
                        match_missing_merchant: bool = False) -> bool:
    """Is there already an expense with this date, merchant and amount in the trip?

    Without a merchant there is nothing reliable to compare, so the manual form gets False. The
    CSV import passes match_missing_merchant=True: a row with no merchant then matches an existing
    row with no merchant, so re-uploading a date+amount file does not double it.
    """
    if not merchant and not match_missing_merchant:
        return False
    return count_trip_expenses(trip_id, date, merchant, amount) > 0


def set_active_trip(trip_id: int | None) -> None:
    """Make `trip_id` the one trip that Apple Pay expenses go to; None ends it (no active trip)."""
    with _conn() as con:
        con.execute("UPDATE trips SET active = 0")
        if trip_id is not None:
            con.execute("UPDATE trips SET active = 1 WHERE id = ? AND deleted = 0", (trip_id,))


def get_active_trip() -> dict | None:
    """The active trip as {"id", "name"}, or None. A deleted trip is never active."""
    with _conn() as con:
        row = con.execute(
            "SELECT id, name FROM trips WHERE active = 1 AND deleted = 0 ORDER BY id LIMIT 1"
        ).fetchone()
    return {"id": row[0], "name": row[1]} if row else None


def count_all_trip_expense_rows() -> int:
    """Every saved trip expense, deleted ones and those of deleted trips too. Used by /metrics:
    like the main rows count, it comes from the database, so a restart does not reset it."""
    with _conn() as con:
        return con.execute("SELECT COUNT(*) FROM trip_expenses").fetchone()[0]


def delete_trip(trip_id: int) -> None:
    """Hide a trip together with its expenses (soft delete; restore_trip brings it all back).

    The expenses themselves are left untouched, so an expense deleted earlier stays deleted
    after the trip is restored.
    """
    with _conn() as con:
        con.execute("UPDATE trips SET deleted = 1 WHERE id = ?", (trip_id,))


def restore_trip(trip_id: int) -> None:
    with _conn() as con:
        con.execute("UPDATE trips SET deleted = 0 WHERE id = ?", (trip_id,))


def delete_trip_expense(expense_id: int) -> None:
    """Soft delete: the row is kept so the deletion can be undone."""
    with _conn() as con:
        con.execute("UPDATE trip_expenses SET deleted = 1 WHERE id = ?", (expense_id,))


def restore_trip_expense(expense_id: int) -> None:
    with _conn() as con:
        con.execute("UPDATE trip_expenses SET deleted = 0 WHERE id = ?", (expense_id,))


def fetch_trip_expense(expense_id: int, include_deleted: bool = False) -> dict | None:
    sql = """SELECT id, trip_id, amount, merchant, category, description, date
             FROM trip_expenses WHERE id = ?"""
    if not include_deleted:
        sql += (
            " AND deleted = 0"
            " AND trip_id IN (SELECT id FROM trips WHERE deleted = 0)"
        )
    with _conn() as con:
        con.row_factory = sqlite3.Row
        row = con.execute(sql, (expense_id,)).fetchone()
    return dict(row) if row else None


def update_trip_expense(
    expense_id: int,
    amount: float,
    merchant: str | None,
    category: str,
    description: str | None,
    date: str,
) -> None:
    with _conn() as con:
        con.execute(
            """UPDATE trip_expenses
               SET amount=?, merchant=?, category=?, description=?, date=?
               WHERE id=?""",
            (amount, merchant, category, description, date, expense_id),
        )
