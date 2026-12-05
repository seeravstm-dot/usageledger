"""Consistent local review: never net missing revenue against overcharges."""
from __future__ import annotations
from collections import Counter, defaultdict

from .core import Store, period_bounds

SQL = """
SELECT u.*, r.revision, r.effective_day, r.unit_minor
FROM usage u
LEFT JOIN rates r ON r.revision=(
  SELECT r2.revision FROM rates r2
  WHERE r2.plan=u.plan AND r2.meter=u.meter AND r2.currency=u.currency
  AND r2.effective_day<=u.day ORDER BY r2.effective_day DESC LIMIT 1
)
WHERE u.day>=? AND u.day<? ORDER BY u.event_id
"""


def reconcile(store: Store, period: str) -> dict:
    start, end = period_bounds(period)
    flags = Counter()
    accounts = defaultdict(lambda: {"expected_minor": 0, "matched_invoice_minor": 0,
                                    "leakage_minor": 0, "overcharge_minor": 0,
                                    "unrated_invoice_minor": 0, "unlinked_invoice_minor": 0})
    findings = []
    store.db.execute("BEGIN")
    try:
        lines = defaultdict(list)
        for row in store.db.execute(
            "SELECT * FROM invoices WHERE period=? ORDER BY line_id", (period,)
        ):
            lines[row["event_id"]].append(dict(row))
        events_seen = 0
        for event in store.db.execute(SQL, (start, end)):
            events_seen += 1
            proof = dict(event)
            row_lines = lines.pop(event["event_id"], [])
            valid, invalid = [], []
            for line in row_lines:
                (valid if line["account"] == event["account"] and line["currency"] == event["currency"]
                 else invalid).append(line)
            valid_minor = sum(line["amount_minor"] for line in valid)
            for line in invalid:
                accounts[(line["account"], line["currency"])]["unlinked_invoice_minor"] += line["amount_minor"]
            row_flags = []
            if invalid:
                row_flags.append("OWNER_OR_CURRENCY_MISMATCH")
            if len(valid) > 1:
                row_flags.append("MULTIPLE_INVOICE_LINES")
            if not valid:
                row_flags.append("MISSING_INVOICE_LINE")
            totals = accounts[(event["account"], event["currency"])]
            expected = None
            delta = None
            if event["revision"] is None:
                row_flags.append("UNKNOWN_RATE")
                totals["unrated_invoice_minor"] += valid_minor
            else:
                expected = event["units"] * event["unit_minor"]
                delta = expected - valid_minor
                totals["expected_minor"] += expected
                totals["matched_invoice_minor"] += valid_minor
                totals["leakage_minor"] += max(delta, 0)
                totals["overcharge_minor"] += max(-delta, 0)
                if valid and any(line["amount_minor"] != line["units"] * event["unit_minor"] for line in valid):
                    row_flags.append("RATE_DRIFT")
            if valid and sum(line["units"] for line in valid) != event["units"]:
                row_flags.append("QUANTITY_DRIFT")
            if row_flags:
                flags.update(row_flags)
                findings.append({"event": proof, "flags": row_flags, "expected_minor": expected,
                                 "matched_invoice_minor": valid_minor, "delta_minor": delta, "invoice_lines": row_lines})
        for event_id, row_lines in sorted(lines.items()):
            origin = store.db.execute("SELECT day FROM usage WHERE event_id=?", (event_id,)).fetchone()
            flag = "WRONG_BILLING_PERIOD" if origin else "ORPHAN_INVOICE_LINE"
            flags[flag] += len(row_lines)
            for line in row_lines:
                accounts[(line["account"], line["currency"])]["unlinked_invoice_minor"] += line["amount_minor"]
            findings.append({"event": {"event_id": event_id, "day": origin["day"] if origin else None},
                             "flags": [flag], "expected_minor": None, "matched_invoice_minor": None,
                             "delta_minor": None, "invoice_lines": row_lines})
    finally:
        store.db.rollback()
    per_currency = defaultdict(Counter)
    for (_, currency), amounts in accounts.items():
        per_currency[currency].update(amounts)
    return {"schema_version": 1, "period": period, "events_seen": events_seen,
            "flags": dict(sorted(flags.items())), "currencies": dict(sorted(per_currency.items())),
            "accounts": [{"account": key[0], "currency": key[1], **amount}
                         for key, amount in sorted(accounts.items())], "findings": findings}
