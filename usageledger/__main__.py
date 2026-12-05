from __future__ import annotations
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import platform
import sqlite3
import sys
import tempfile
from time import perf_counter

from .core import InputError, Store, TABLES
from .html_report import render
from .reconcile import reconcile
from .synthetic import PERIOD, RATES, events, expected, invoices, write_fixture


def no_duplicate_keys(pairs):
    d = {}
    for key, val in pairs:
        if key in d:
            raise InputError(f"repeated JSON field {key}")
        d[key] = val
    return d


def read_jsonl(path):
    with Path(path).open(encoding="utf-8") as f:
        for line_n, line in enumerate(f, 1):
            if not line.strip():
                continue
            if len(line) > 65_536:
                raise InputError(f"{path}:{line_n}: line exceeds character limit")
            try:
                yield json.loads(line, object_pairs_hook=no_duplicate_keys)
            except (json.JSONDecodeError, InputError) as exc:
                raise InputError(f"{path}:{line_n}: {exc}") from None


def persist(root, report):
    root.mkdir(parents=True, exist_ok=True)
    for filename, value in (("index.html", render(report)), ("report.json", json.dumps(report, ensure_ascii=False, indent=2))):
        path = root / filename
        with tempfile.NamedTemporaryFile(dir=root, encoding="utf-8", mode="w", delete=False) as f:
            f.write(value)
        Path(f.name).replace(path)


def benchmark(n):
    with tempfile.TemporaryDirectory() as d:
        start = perf_counter()
        path = Path(d) / "ledger.sqlite"
        with Store(path) as store:
            imports = {name: asdict(store.ingest(name, rows)) for name, rows in
                       (("rates", RATES), ("usage", events(n)), ("invoices", invoices(n)))}
        loaded = perf_counter()
        with Store(path) as store:
            repeated = asdict(store.ingest("usage", events(n)))
            report = reconcile(store, PERIOD)
            integrity = store.db.execute("PRAGMA quick_check").fetchone()[0]
        finished = perf_counter()
        amounts, flags, dupes = expected(n)
        checks = {"amounts": report["currencies"]["RUB"] == amounts,
                  "flags": report["flags"] == flags,
                  "invoice_dedup": imports["invoices"]["duplicates"] == dupes,
                  "durable_usage_replay": repeated == {"inserted": 0, "duplicates": n},
                  "integrity": integrity == "ok"}
        if not all(checks.values()):
            raise RuntimeError(f"independent reconciliation checks failed: {checks}")
        return {"recorded_numbers_are_synthetic": True, "usage_events": n, "imports": imports,
                "usage_replay": repeated, "checks": checks, "rub_minor": amounts,
                "flags": flags, "finding_rows": len(report["findings"]),
                "seconds": {"load": round(loaded - start, 3), "replay_report_integrity": round(finished - loaded, 3),
                            "total": round(finished - start, 3)},
                "database_bytes": path.stat().st_size,
                "environment": {"architecture": platform.machine(), "python": platform.python_version(),
                                "sqlite": sqlite3.sqlite_version}}


def main():
    root = argparse.ArgumentParser(description="SaaS usage and invoice reconciliation")
    cmd = root.add_subparsers(dest="cmd", required=True)
    fixture = cmd.add_parser("fixture", help="Generate deterministic JSONL files")
    fixture.add_argument("--out", type=Path, required=True)
    fixture.add_argument("--events", type=int, default=60)
    bench = cmd.add_parser("benchmark")
    bench.add_argument("--events", type=int, default=100_000)
    ingest = cmd.add_parser("ingest")
    ingest.add_argument("--db", type=Path, required=True)
    ingest.add_argument("--stream", choices=TABLES, required=True)
    ingest.add_argument("file", type=Path)
    audit = cmd.add_parser("audit")
    audit.add_argument("--db", type=Path, required=True)
    audit.add_argument("--period", required=True)
    audit.add_argument("--out", type=Path, required=True)
    demo = cmd.add_parser("demo", help="Build an offline HTML dashboard in one command")
    demo.add_argument("--out", type=Path, default=Path("local-report"))
    demo.add_argument("--events", type=int, default=300)
    a = root.parse_args()
    try:
        if getattr(a, "events", 1) < 1:
            raise InputError("events must be positive")
        if a.cmd == "fixture":
            write_fixture(a.out, a.events)
            result = {"fixture": str(a.out)}
        elif a.cmd == "benchmark":
            result = benchmark(a.events)
        elif a.cmd == "ingest":
            with Store(a.db) as store:
                result = asdict(store.ingest(a.stream, read_jsonl(a.file)))
        elif a.cmd == "audit":
            if not a.db.is_file():
                raise InputError("database does not exist")
            with Store(a.db) as store:
                report = reconcile(store, a.period)
            persist(a.out, report)
            result = {"audit": str(a.out), "usage_events": report["events_seen"], "findings": len(report["findings"])}
        else:
            with tempfile.TemporaryDirectory() as tmp:
                with Store(Path(tmp) / "ledger.sqlite") as store:
                    for name, rows in (("rates", RATES), ("usage", events(a.events)), ("invoices", invoices(a.events))):
                        store.ingest(name, rows)
                    report = reconcile(store, PERIOD)
                persist(a.out, report)
                result = {"demo": str(a.out), "usage_events": report["events_seen"], "findings": len(report["findings"])}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (InputError, OSError, sqlite3.Error) as exc:
        print(f"usageledger: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
