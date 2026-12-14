# expense_tracker_agent/db.py
import csv as _csv
import logging
import math
import re as _re
import sqlite3
from contextlib import contextmanager
from datetime import date as _date_cls, datetime
from pathlib import Path
from typing import Optional

from expense_tracker_agent.metrics import METRICS
from expense_tracker_agent.paths import resolve_db_path

DB_PATH = resolve_db_path("EXPENSE_DB_PATH", "expenses.db")

_MERCHANT_CANONICAL: dict[str, str] = {
    "aldi":      "Aldi",
    "edeka":     "Edeka",
    "lidl":      "Lidl",
    "netto":     "Netto",
    "dm":        "dm",
    "müller":    "Müller",
    "muller":    "Müller",
    "rewe":      "Rewe",
    "action":    "Action",
    "tedi":      "Tedi",
    "woolworth": "Woolworth",
    "amazon":    "Amazon",
    "rossmann":  "Rossmann",
    "kaufland":  "Kaufland",
}


# `expenses.source` values for expenses saved while Gemini was unavailable.
OFFLINE_SOURCES = ("chat_offline", "chat_backup_ai")
# Set once such an expense has been re-checked by Gemini, or edited by the user.
SOURCE_AI_RECHECKED = "ai_chat"
SOURCE_REVIEWED = "chat_reviewed"


def known_merchant_names() -> list[str]:
    """Lower-case names of merchants with a canonical spelling."""
    return list(_MERCHANT_CANONICAL)


def normalize_merchant(name: str | None) -> str | None:
    if name is None:
        return None
    stripped = name.strip()
    if not stripped:
        return None
    return _MERCHANT_CANONICAL.get(stripped.lower(), stripped)


@contextmanager
def _conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with _conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                amount    REAL    NOT NULL,
                merchant  TEXT,
                category  TEXT    NOT NULL,
                description TEXT  NOT NULL,
                date      TEXT    NOT NULL,
                timestamp TEXT    NOT NULL,
                source    TEXT    NOT NULL DEFAULT 'manual',
                deleted   INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Migration: add deleted column to pre-existing databases
        existing_cols = [r[1] for r in conn.execute("PRAGMA table_info(expenses)").fetchall()]
        if "deleted" not in existing_cols:
            conn.execute("ALTER TABLE expenses ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
        # Migration: recurring expenses (see recurring.py). `recurring_id` links a generated
        # expense to its recurring item; the partial unique index makes generation idempotent
        # (a soft-deleted occurrence still holds its slot, so it is never regenerated).
        if "recurring_id" not in existing_cols:
            conn.execute("ALTER TABLE expenses ADD COLUMN recurring_id INTEGER")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS recurring_expenses (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                amount      REAL    NOT NULL,
                merchant    TEXT,
                category    TEXT    NOT NULL,
                description TEXT    NOT NULL,
                frequency   TEXT    NOT NULL,
                start_date  TEXT    NOT NULL,
                end_date    TEXT,
                next_due    TEXT    NOT NULL,
                active      INTEGER NOT NULL DEFAULT 1,
                created_at  TEXT    NOT NULL
            )
        """)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_expenses_recurring "
            "ON expenses(recurring_id, date) WHERE recurring_id IS NOT NULL"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS expense_items (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                parent_id   INTEGER NOT NULL REFERENCES expenses(id),
                amount      REAL    NOT NULL,
                description TEXT    NOT NULL,
                category    TEXT    NOT NULL,
                timestamp   TEXT    NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS budgets (
                category      TEXT PRIMARY KEY,
                monthly_limit REAL NOT NULL
            )
        """)
        # Migration: rename Transport → Commute
        conn.execute("UPDATE expenses SET category = 'Commute' WHERE category = 'Transport'")
        conn.execute("UPDATE expense_items SET category = 'Commute' WHERE category = 'Transport'")
        conn.execute("UPDATE budgets SET category = 'Commute' WHERE category = 'Transport'")
        # Migration: normalize known merchant names to canonical casing
        rows = conn.execute(
            "SELECT id, merchant FROM expenses WHERE merchant IS NOT NULL AND merchant != ''"
        ).fetchall()
        for r in rows:
            normalized = normalize_merchant(r["merchant"])
            if normalized != r["merchant"]:
                conn.execute(
                    "UPDATE expenses SET merchant = ? WHERE id = ?",
                    (normalized, r["id"]),
                )
        # Migration: fix entries where the agent stored "[Store] for [item]" as the
        # full description with no merchant, because these stores weren't yet recognised.
        for lower, canonical in [
            ("action", "Action"),
            ("tedi", "Tedi"),
            ("woolworth", "Woolworth"),
            ("amazon", "Amazon"),
            ("rossmann", "Rossmann"),
            ("kaufland", "Kaufland"),
        ]:
            prefix = lower + " for "
            rows = conn.execute(
                "SELECT id, description FROM expenses "
                "WHERE merchant IS NULL AND lower(description) LIKE ? AND deleted = 0",
                (prefix + "%",),
            ).fetchall()
            for r in rows:
                item = r["description"][len(prefix):].strip()
                if item:
                    conn.execute(
                        "UPDATE expenses SET merchant = ?, description = ? WHERE id = ?",
                        (canonical, item, r["id"]),
                    )
        # Migration: fall back to setting merchant='Amazon' for older rows that mention
        # amazon in the description but don't match the strict "amazon for [item]" shape.
        rows = conn.execute(
            "SELECT id, description FROM expenses WHERE merchant IS NULL AND deleted = 0"
        ).fetchall()
        for r in rows:
            if _re.search(r"\bamazon\b", r["description"], _re.IGNORECASE):
                conn.execute(
                    "UPDATE expenses SET merchant = ? WHERE id = ?",
                    ("Amazon", r["id"]),
                )


def validate_expense_fields(amount, category: Optional[str] = None, date: Optional[str] = None,
                            allow_zero: bool = False, allow_negative: bool = False) -> float:
    """Check what is about to be saved; return the amount rounded to cents.

    Raises ValueError for a non-number, NaN/inf, zero or negative amount, a date that is not ISO
    (YYYY-MM-DD) and, when `category` is given, one that is not in CATEGORIES. The storage layer
    (insert_expense) checks amount and date only; the chat tools also pass the category, because
    that is where the AI can invent one.
    """
    from expense_tracker_agent.tools import CATEGORIES  # tools imports this module

    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        raise ValueError(f"amount must be a number, got {amount!r}")
    if allow_negative:
        # receipt lines can be discounts or deposits (negative); only non-finite numbers are refused
        if not math.isfinite(amount):
            raise ValueError(f"amount must be a finite number, got {amount!r}")
        rounded = round(float(amount), 2)
    else:
        smallest = 0.0 if allow_zero else 0.01
        if not math.isfinite(amount) or amount < 0 or (amount == 0 and not allow_zero):
            raise ValueError(f"amount must be a finite number above 0, got {amount!r}")
        rounded = round(float(amount), 2)
        if rounded < smallest:
            raise ValueError(f"amount must be at least 0.01, got {amount!r}")
    if category is not None and category not in CATEGORIES:
        raise ValueError(f"unknown category {category!r}; valid categories: {', '.join(CATEGORIES)}")
    if date is not None:
        try:
            # fromisoformat alone also accepts '20261201' and '2026-W49-1'; stored dates must sort as text
            if _date_cls.fromisoformat(date).isoformat() != date:
                raise ValueError(date)
        except (TypeError, ValueError):
            raise ValueError(f"date must be YYYY-MM-DD, got {date!r}") from None
    return rounded


def insert_expense(
    amount: float,
    category: str,
    description: str,
    merchant: Optional[str] = None,
    date: Optional[str] = None,
    source: str = "manual",
) -> int:
    d = date or datetime.now().date().isoformat()
    amount = validate_expense_fields(amount, None, d)
    ts = datetime.now().isoformat(timespec="seconds")
    merchant = normalize_merchant(merchant)
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO expenses (amount, merchant, category, description, date, timestamp, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (amount, merchant, category, description, d, ts, source),
        )
        new_id = cur.lastrowid
    METRICS.expense_added(source)
    return new_id


def relabel_source(ids, from_source: str, to_source: str) -> None:
    """Change `source` of the given expenses, only where it currently is `from_source`."""
    ids = list(ids)
    if not ids:
        return
    placeholders = ", ".join("?" for _ in ids)
    with _conn() as conn:
        conn.execute(
            f"UPDATE expenses SET source = ? WHERE source = ? AND id IN ({placeholders})",
            (to_source, from_source, *ids),
        )


def insert_expense_item(parent_id: int, amount: float, description: str, category: str) -> int:
    # a receipt line may have no price (0) or be a discount/deposit (negative); NaN/inf are refused
    amount = validate_expense_fields(amount, allow_zero=True, allow_negative=True)
    ts = datetime.now().isoformat(timespec="seconds")
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO expense_items (parent_id, amount, description, category, timestamp) "
            "VALUES (?, ?, ?, ?, ?)",
            (parent_id, amount, description, category, ts),
        )
        return cur.lastrowid


def fetch_expenses(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_recurring: bool = True,
) -> list[dict]:
    """Non-deleted expenses, oldest first. include_recurring=False drops the expenses that
    recurring items generated (the dashboard hides them so everyday spending stays readable)."""
    sql = "SELECT * FROM expenses WHERE deleted = 0"
    params: list = []
    if not include_recurring:
        sql += " AND source != 'recurring'"
    if start_date:
        sql += " AND date >= ?"
        params.append(start_date)
    if end_date:
        sql += " AND date <= ?"
        params.append(end_date)
    sql += " ORDER BY date ASC, id ASC"
    with _conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def fetch_expense_items(parent_id: int) -> list[dict]:
    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM expense_items WHERE parent_id = ? ORDER BY id",
            (parent_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def fetch_expense_items_by_parent_ids(parent_ids: list[int]) -> dict[int, list[dict]]:
    if not parent_ids:
        return {}
    placeholders = ",".join("?" for _ in parent_ids)
    with _conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM expense_items WHERE parent_id IN ({placeholders}) ORDER BY parent_id, id",
            parent_ids,
        ).fetchall()
    grouped: dict[int, list[dict]] = {pid: [] for pid in parent_ids}
    for row in rows:
        item = dict(row)
        grouped[item["parent_id"]].append(item)
    return grouped


def expense_exists(date: str, merchant: str, amount: float) -> bool:
    merchant = normalize_merchant(merchant)   # '' and None both mean "no merchant" (NULL)
    with _conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM expenses WHERE deleted=0 AND date=? AND merchant IS ? "
            "AND ROUND(amount, 2)=ROUND(?, 2)",
            (date, merchant, amount),
        ).fetchone()
    return row is not None


def find_parent_expense(merchant: str, date: str) -> Optional[int]:
    merchant = normalize_merchant(merchant)
    with _conn() as conn:
        row = conn.execute(
            "SELECT id FROM expenses WHERE deleted=0 AND merchant IS ? AND date=? ORDER BY id DESC LIMIT 1",
            (merchant, date),
        ).fetchone()
    return row["id"] if row else None


def delete_expense(expense_id: int) -> None:
    with _conn() as conn:
        conn.execute("UPDATE expenses SET deleted = 1 WHERE id = ?", (expense_id,))


def restore_expense(expense_id: int) -> None:
    with _conn() as conn:
        conn.execute("UPDATE expenses SET deleted = 0 WHERE id = ?", (expense_id,))


# ── Recurring expenses ────────────────────────────────────────────────────────

def insert_recurring(
    amount: float,
    category: str,
    description: str,
    merchant: Optional[str],
    frequency: str,
    start_date: str,
    end_date: Optional[str],
    next_due: str,
) -> int:
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO recurring_expenses "
            "(amount, merchant, category, description, frequency, start_date, end_date, "
            "next_due, active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (amount, normalize_merchant(merchant), category, description, frequency,
             start_date, end_date, next_due, datetime.now().isoformat(timespec="seconds")),
        )
        return cur.lastrowid


def fetch_recurring() -> list[dict]:
    with _conn() as conn:
        rows = conn.execute("SELECT * FROM recurring_expenses ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def fetch_recurring_item(recurring_id: int) -> Optional[dict]:
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM recurring_expenses WHERE id = ?", (recurring_id,)
        ).fetchone()
    return dict(row) if row else None


def update_recurring(
    recurring_id: int,
    amount: float,
    category: str,
    description: str,
    merchant: Optional[str],
    frequency: str,
    start_date: str,
    end_date: Optional[str],
    next_due: str,
) -> bool:
    """Update every editable field. Returns False if the item does not exist."""
    with _conn() as conn:
        cur = conn.execute(
            "UPDATE recurring_expenses SET amount = ?, category = ?, description = ?, "
            "merchant = ?, frequency = ?, start_date = ?, end_date = ?, next_due = ? "
            "WHERE id = ?",
            (amount, category, description, normalize_merchant(merchant), frequency,
             start_date, end_date, next_due, recurring_id),
        )
        return cur.rowcount > 0


def set_recurring_next_due(recurring_id: int, next_due: str) -> None:
    with _conn() as conn:
        conn.execute(
            "UPDATE recurring_expenses SET next_due = ? WHERE id = ?", (next_due, recurring_id)
        )


def set_recurring_active(recurring_id: int, active: bool, next_due: Optional[str] = None) -> None:
    """Pause or resume; resuming also sets the next due date (no back-fill of the pause)."""
    with _conn() as conn:
        if next_due is None:
            conn.execute(
                "UPDATE recurring_expenses SET active = ? WHERE id = ?",
                (1 if active else 0, recurring_id),
            )
        else:
            conn.execute(
                "UPDATE recurring_expenses SET active = ?, next_due = ? WHERE id = ?",
                (1 if active else 0, next_due, recurring_id),
            )


def delete_recurring(recurring_id: int) -> None:
    """Remove the schedule; expenses it already generated stay as normal history."""
    with _conn() as conn:
        conn.execute("DELETE FROM recurring_expenses WHERE id = ?", (recurring_id,))


def insert_recurring_occurrence(
    recurring_id: int,
    amount: float,
    category: str,
    description: str,
    merchant: Optional[str],
    date: str,
) -> bool:
    """Insert one generated expense; returns False if that occurrence already exists."""
    ts = datetime.now().isoformat(timespec="seconds")
    with _conn() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO expenses "
            "(amount, merchant, category, description, date, timestamp, source, recurring_id) "
            "VALUES (?, ?, ?, ?, ?, ?, 'recurring', ?)",
            (amount, normalize_merchant(merchant), category, description, date, ts, recurring_id),
        )
        inserted = cur.rowcount > 0
    if inserted:
        METRICS.expense_added("recurring")
    return inserted


def fetch_expenses_by_source(sources) -> list[dict]:
    """Non-deleted expenses whose `source` is one of `sources`, oldest first."""
    sources = tuple(sources)
    if not sources:
        return []
    placeholders = ", ".join("?" for _ in sources)
    with _conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM expenses WHERE deleted = 0 AND source IN ({placeholders}) "
            "ORDER BY date ASC, id ASC",
            sources,
        ).fetchall()
    return [dict(r) for r in rows]


def expense_rows_by_source() -> dict[str, int]:
    """Every saved row (deleted ones too) per `source`. Used by /metrics: unlike a counter in memory,
    it does not reset when the app restarts, so the dashboard can show exact numbers."""
    with _conn() as conn:
        rows = conn.execute("SELECT source, COUNT(*) AS n FROM expenses GROUP BY source").fetchall()
    return {(r["source"] or "other"): r["n"] for r in rows}


def count_expenses_by_source(sources) -> int:
    sources = tuple(sources)
    if not sources:
        return 0
    placeholders = ", ".join("?" for _ in sources)
    with _conn() as conn:
        return conn.execute(
            f"SELECT COUNT(*) FROM expenses WHERE deleted = 0 AND source IN ({placeholders})",
            sources,
        ).fetchone()[0]


def update_expense_source(expense_id: int, source: str) -> None:
    with _conn() as conn:
        conn.execute("UPDATE expenses SET source = ? WHERE id = ?", (source, expense_id))


def update_expense_category(expense_id: int, category: str) -> None:
    with _conn() as conn:
        conn.execute(
            "UPDATE expenses SET category = ? WHERE id = ?",
            (category, expense_id),
        )


def fetch_expense(expense_id: int) -> Optional[dict]:
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM expenses WHERE id = ?", (expense_id,)
        ).fetchone()
    return dict(row) if row else None


def update_expense(
    expense_id: int,
    amount: float,
    merchant: Optional[str],
    category: str,
    description: str,
    date: str,
) -> None:
    merchant = normalize_merchant(merchant)
    with _conn() as conn:
        conn.execute(
            "UPDATE expenses SET amount=?, merchant=?, category=?, description=?, date=? WHERE id=?",
            (amount, merchant, category, description, date, expense_id),
        )


def get_all_budgets() -> dict[str, float]:
    with _conn() as conn:
        rows = conn.execute("SELECT category, monthly_limit FROM budgets").fetchall()
    return {r["category"]: r["monthly_limit"] for r in rows}


def set_budget(category: str, monthly_limit: float | None) -> None:
    with _conn() as conn:
        if monthly_limit is None or monthly_limit <= 0:
            conn.execute("DELETE FROM budgets WHERE category = ?", (category,))
        else:
            conn.execute(
                "INSERT INTO budgets (category, monthly_limit) VALUES (?, ?) "
                "ON CONFLICT(category) DO UPDATE SET monthly_limit=excluded.monthly_limit",
                (category, monthly_limit),
            )


def migrate_from_csv(csv_path: Path) -> int:
    if not csv_path.exists():
        return 0
    count = 0
    with open(csv_path, newline="") as f:
        for row in _csv.DictReader(f):
            # one bad legacy row must not stop the app from starting: skip and log it
            try:
                amount = float(row["amount"])
                merchant = row.get("merchant") or None
                if expense_exists(row["date"], merchant or "", amount):
                    continue
                insert_expense(
                    amount=amount,
                    category=row["category"],
                    description=row["description"],
                    merchant=merchant,
                    date=row["date"],
                    source="csv_import",
                )
                count += 1
            except (ValueError, KeyError, TypeError) as exc:
                logging.getLogger(__name__).warning("expenses.csv row skipped (%s): %r", exc, row)
    return count
