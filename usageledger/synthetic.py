"""Synthetic usage and invoice fixture with an independent aggregate oracle."""
from __future__ import annotations
import json
from itertools import chain
from pathlib import Path

PERIOD = "2026-06"
RATES = [
    {"revision": "r-old", "plan": "pro", "meter": "inference", "currency": "RUB",
     "effective_day": "2026-05-01", "unit_minor": 7},
    {"revision": "r-new", "plan": "pro", "meter": "inference", "currency": "RUB",
     "effective_day": "2026-06-16", "unit_minor": 11},
]


def events(n):
    for i in range(n):
        yield {"event_id": f"U{i:07}", "account": f"tenant-{i % 137:03}", "plan": "pro",
               "meter": "inference", "currency": "RUB", "day": f"2026-06-{i % 30 + 1:02}",
               "units": 100}


def invoices(n):
    for i, event in enumerate(events(n)):
        scenario = i % 10
        if scenario == 0:
            continue
        rate = 7 if i % 30 < 15 else 11
        amount = 100 * rate + {2: -100, 3: 100}.get(scenario, 0)
        line = {"line_id": f"L{i:07}", "invoice_id": f"INV-{event['account']}",
                "event_id": event["event_id"], "account": event["account"] if scenario != 4 else "foreign",
                "currency": "RUB", "period": PERIOD, "units": 100, "amount_minor": amount}
        yield line
        if scenario == 1:
            yield dict(line)  # Exact duplicate transport replay.
            yield {**line, "line_id": line["line_id"] + "-second"}  # Separate charge.
    yield {"line_id": "L-orphan", "invoice_id": "INV-foreign",
           "event_id": "unknown", "account": "foreign", "currency": "RUB",
           "period": PERIOD, "units": 100, "amount_minor": 321}


def expected(n):
    """Compute totals by multiplicity of a 30-event period, not via fixture import."""
    out = {"expected_minor": 0, "matched_invoice_minor": 0, "leakage_minor": 0,
           "overcharge_minor": 0, "unrated_invoice_minor": 0, "unlinked_invoice_minor": 321}
    counts = {"MISSING_INVOICE_LINE": 0, "MULTIPLE_INVOICE_LINES": 0, "ORPHAN_INVOICE_LINE": 1,
              "OWNER_OR_CURRENCY_MISMATCH": 0, "QUANTITY_DRIFT": 0, "RATE_DRIFT": 0}
    duplicates = 0
    for offset in range(30):
        times = n // 30 + (offset < n % 30)
        if not times:
            continue
        amount = 700 if offset < 15 else 1100
        scenario = offset % 10
        out["expected_minor"] += amount * times
        if scenario in (0, 4):
            counts["MISSING_INVOICE_LINE"] += times
            out["leakage_minor"] += amount * times
            if scenario == 4:
                counts["OWNER_OR_CURRENCY_MISMATCH"] += times
                out["unlinked_invoice_minor"] += amount * times
        else:
            out["matched_invoice_minor"] += {
                1: 2 * amount, 2: amount - 100, 3: amount + 100
            }.get(scenario, amount) * times
            if scenario == 1:
                duplicates += times
                counts["MULTIPLE_INVOICE_LINES"] += times
                counts["QUANTITY_DRIFT"] += times
                out["overcharge_minor"] += amount * times
            if scenario == 2:
                counts["RATE_DRIFT"] += times
                out["leakage_minor"] += 100 * times
            if scenario == 3:
                counts["RATE_DRIFT"] += times
                out["overcharge_minor"] += 100 * times
    return out, {key: value for key, value in counts.items() if value}, duplicates


def write_fixture(root: Path, n: int):
    root.mkdir(parents=True, exist_ok=True)
    for name, rows in (("rates", RATES), ("usage", events(n)), ("invoices", invoices(n))):
        with (root / f"{name}.jsonl").open("x", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, separators=(",", ":")) + "\n")
