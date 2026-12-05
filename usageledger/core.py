from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable

IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}\Z")
CCY = re.compile(r"[A-Z]{3}\Z")
ACCOUNTING_MIN = date(2000, 1, 1)
ACCOUNTING_MAX = date(2099, 12, 31)
TABLES = {
    "rates": ("revision", "plan", "meter", "currency", "effective_day", "unit_minor"),
    "usage": ("event_id", "account", "plan", "meter", "currency", "day", "units"),
    "invoices": ("line_id", "invoice_id", "event_id", "account", "currency", "period", "units", "amount_minor"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS rates (
  revision TEXT PRIMARY KEY NOT NULL, plan TEXT NOT NULL, meter TEXT NOT NULL,
  currency TEXT NOT NULL, effective_day TEXT NOT NULL, unit_minor INTEGER NOT NULL,
  UNIQUE (plan, meter, currency, effective_day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS usage (
  event_id TEXT PRIMARY KEY NOT NULL, account TEXT NOT NULL, plan TEXT NOT NULL,
  meter TEXT NOT NULL, currency TEXT NOT NULL, day TEXT NOT NULL, units INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS usage_period ON usage(day);
CREATE TABLE IF NOT EXISTS invoices (
  line_id TEXT PRIMARY KEY NOT NULL, invoice_id TEXT NOT NULL, event_id TEXT NOT NULL,
  account TEXT NOT NULL, currency TEXT NOT NULL, period TEXT NOT NULL,
  units INTEGER NOT NULL, amount_minor INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS invoice_period ON invoices(period);
CREATE INDEX IF NOT EXISTS invoice_event ON invoices(event_id);
"""


class InputError(ValueError):
    """Input cannot be interpreted without losing evidence."""


@dataclass
class ImportStats:
    inserted: int = 0
    duplicates: int = 0


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def ingest(self, stream: str, records: Iterable[dict]) -> ImportStats:
        """Commit one input stream atomically. Replays no-op, mutations abort."""
        fields = TABLES[stream]
        stats = ImportStats()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            insert = f"INSERT INTO {stream} VALUES ({','.join('?' for _ in fields)})"
            by_id = f"SELECT * FROM {stream} WHERE {fields[0]}=?"
            for i, record in enumerate(records, 1):
                try:
                    row = validate(stream, record)
                    try:
                        self.db.execute(insert, row)
                    except sqlite3.IntegrityError:
                        old = self.db.execute(by_id, (row[0],)).fetchone()
                        if old is not None and tuple(old) == row:
                            stats.duplicates += 1
                            continue
                        raise InputError("ID reused with a different payload or overlapping rate revision") from None
                    stats.inserted += 1
                except InputError as exc:
                    raise InputError(f"{stream} record {i}: {exc}") from None
        return stats


def parse_day(value: str) -> date:
    if not isinstance(value, str):
        raise InputError("expected date string")
    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise InputError("expected YYYY-MM-DD") from None
    if result.isoformat() != value or not ACCOUNTING_MIN <= result <= ACCOUNTING_MAX:
        raise InputError("date outside supported YYYY-MM-DD range 2000-2099")
    return result


def period_bounds(value: str) -> tuple[str, str]:
    if not isinstance(value, str) or len(value) != 7:
        raise InputError("expected billing period YYYY-MM")
    start = parse_day(value + "-01")
    end = date(start.year + (start.month == 12), 1 if start.month == 12 else start.month + 1, 1)
    return start.isoformat(), end.isoformat()


def validate(stream: str, row: dict) -> tuple:
    if not isinstance(row, dict):
        raise InputError("expected JSON object")
    fields = TABLES[stream]
    if set(row) != set(fields):
        raise InputError("fields must be exactly " + ", ".join(fields))
    for key in fields:
        value = row[key]
        if key in {"units", "unit_minor", "amount_minor"}:
            cap = {"units": 1_000_000, "unit_minor": 1_000_000, "amount_minor": 1_000_000_000_000}[key]
            floor = 1 if key == "units" else 0
            if type(value) is not int or not floor <= value <= cap:
                raise InputError(f"{key} must be an integer in [{floor}, {cap}]")
        elif key in {"day", "effective_day"}:
            parse_day(value)
        elif key == "period":
            period_bounds(value)
        elif key == "currency":
            if not isinstance(value, str) or not CCY.fullmatch(value):
                raise InputError("currency must have three uppercase ASCII letters")
        elif not isinstance(value, str) or not IDENT.fullmatch(value):
            raise InputError(f"invalid {key}")
    return tuple(row[key] for key in fields)
