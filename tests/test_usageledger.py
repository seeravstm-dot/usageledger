from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from usageledger.__main__ import benchmark
from usageledger.core import InputError, Store, period_bounds
from usageledger.reconcile import reconcile
from usageledger.synthetic import PERIOD, RATES, events, invoices


class LedgerTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "ledger.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.store.ingest("rates", RATES)

    def usage(self, **kwargs):
        return {**next(events(1)), **kwargs}

    def line(self, **kwargs):
        return {**next(invoices(2)), "line_id": "L", "event_id": "U0000000", "account": "tenant-000", **kwargs}

    def test_rate_revision_boundary_uses_latest_effective_day(self):
        self.store.ingest("usage", [self.usage(day="2026-06-15"), self.usage(event_id="next", day="2026-06-16")])
        findings = {r["event"]["event_id"]: r for r in reconcile(self.store, PERIOD)["findings"]}
        self.assertEqual((findings["U0000000"]["event"]["revision"], findings["U0000000"]["expected_minor"]), ("r-old", 700))
        self.assertEqual((findings["next"]["event"]["revision"], findings["next"]["expected_minor"]), ("r-new", 1100))

    def test_duplicate_replay_and_extra_distinct_line_are_different(self):
        self.store.ingest("usage", [self.usage()])
        stats = self.store.ingest("invoices", [self.line(), self.line(), self.line(line_id="second")])
        self.assertEqual((stats.inserted, stats.duplicates), (2, 1))
        report = reconcile(self.store, PERIOD)
        self.assertEqual(report["flags"], {"MULTIPLE_INVOICE_LINES": 1, "QUANTITY_DRIFT": 1})
        self.assertEqual(report["currencies"]["RUB"]["overcharge_minor"], 700)
        self.assertEqual(len(report["findings"][0]["invoice_lines"]), 2)

    def test_mutation_rolls_back_prior_rows_even_when_import_is_lazy(self):
        self.store.ingest("usage", [self.usage()])
        def hostile_batch():
            yield self.usage(event_id="fresh")
            yield self.usage(units=999)
        with self.assertRaisesRegex(InputError, "record 2"):
            self.store.ingest("usage", hostile_batch())
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM usage").fetchone()[0], 1)
        self.assertEqual(self.store.db.execute("SELECT units FROM usage LIMIT 1").fetchone()[0], 100)

    def test_rate_collision_cannot_rewrite_revision(self):
        revision = {**RATES[0], "revision": "r-conflict", "unit_minor": 3}
        with self.assertRaisesRegex(InputError, "overlapping"):
            self.store.ingest("rates", [revision])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM rates").fetchone()[0], 2)

    def test_unknown_tariff_is_not_estimated_as_leakage(self):
        self.store.ingest("usage", [self.usage(plan="absent")])
        self.store.ingest("invoices", [self.line()])
        report = reconcile(self.store, PERIOD)
        self.assertIsNone(report["findings"][0]["expected_minor"])
        self.assertEqual(report["currencies"]["RUB"]["leakage_minor"], 0)
        self.assertEqual(report["currencies"]["RUB"]["unrated_invoice_minor"], 700)

    def test_mismatched_currency_never_nets_against_expected(self):
        self.store.ingest("usage", [self.usage()])
        self.store.ingest("invoices", [self.line(currency="USD")])
        report = reconcile(self.store, PERIOD)
        self.assertEqual(report["currencies"]["RUB"]["leakage_minor"], 700)
        self.assertEqual(report["currencies"]["USD"]["unlinked_invoice_minor"], 700)
        self.assertEqual(report["flags"]["OWNER_OR_CURRENCY_MISMATCH"], 1)

    def test_in_two_currencies_no_implicit_fx_conversion(self):
        self.store.ingest("rates", [{**RATES[0], "revision": "r-usd", "currency": "USD"}])
        self.store.ingest("usage", [self.usage(currency="USD"), self.usage(event_id="RUB")])
        report = reconcile(self.store, PERIOD)
        self.assertEqual(set(report["currencies"]), {"USD", "RUB"})
        self.assertEqual([r["leakage_minor"] for r in report["currencies"].values()], [700, 700])

    def test_unlinked_and_wrong_period_are_distinguished(self):
        self.store.ingest("usage", [self.usage(day="2026-05-31")])
        self.store.ingest("invoices", [self.line(), self.line(line_id="orphan", event_id="never-seen")])
        report = reconcile(self.store, PERIOD)
        self.assertEqual(report["flags"], {"ORPHAN_INVOICE_LINE": 1, "WRONG_BILLING_PERIOD": 1})
        self.assertEqual(report["currencies"]["RUB"]["leakage_minor"], 0)
        self.assertEqual(report["currencies"]["RUB"]["unlinked_invoice_minor"], 1400)

    def test_bool_not_integer_and_day_validation(self):
        for row in [self.usage(units=True), self.usage(day="2026-06-31"), self.usage(day="20260601")]:
            with self.assertRaises(InputError):
                self.store.ingest("usage", [row])
        self.assertEqual(period_bounds("2026-12"), ("2026-12-01", "2027-01-01"))

    def test_valid_date_rate_and_units_can_still_flag_quantity(self):
        self.store.ingest("usage", [self.usage()])
        self.store.ingest("invoices", [self.line(units=50, amount_minor=350)])
        report = reconcile(self.store, PERIOD)
        self.assertEqual(report["flags"], {"QUANTITY_DRIFT": 1})
        self.assertEqual(report["currencies"]["RUB"]["leakage_minor"], 350)

    def test_net_is_not_the_opportunity(self):
        self.store.ingest("usage", [self.usage(), self.usage(event_id="next")])
        self.store.ingest("invoices", [self.line(amount_minor=600), self.line(line_id="L2", event_id="next", amount_minor=800)])
        report = reconcile(self.store, PERIOD)["currencies"]["RUB"]
        self.assertEqual(report["expected_minor"], report["matched_invoice_minor"])
        self.assertEqual((report["leakage_minor"], report["overcharge_minor"]), (100, 100))

    def test_reopen_preserves_idempotency(self):
        with Store(self.path) as other:
            self.assertEqual(other.ingest("usage", [self.usage()]).inserted, 1)
        with Store(self.path) as other:
            self.assertEqual(other.ingest("usage", [self.usage()]).duplicates, 1)


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-m", "usageledger", *map(str, args)], capture_output=True, check=False)

    def test_benchmark_nonmultiple_of_30(self):
        proof = benchmark(317)
        self.assertTrue(all(proof["checks"].values()))
        self.assertEqual(proof["usage_replay"]["duplicates"], 317)

    def test_public_demo_entrypoint(self):
        with tempfile.TemporaryDirectory() as p:
            process = self.run_cli("demo", "--out", p, "--events", 31)
            self.assertEqual(process.returncode, 0, process.stderr)
            data = json.loads((Path(p) / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(data["events_seen"], 31)
            html = (Path(p) / "index.html").read_text(encoding="utf-8")
            self.assertIn("UsageLedger", html)
            self.assertIn("<details>", html)
            self.assertNotIn("<script", html)

    def test_audit_through_real_jsonl_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = root / "input"
            db = root / "ledger.sqlite"
            self.assertEqual(self.run_cli("fixture", "--out", inputs, "--events", 21).returncode, 0)
            for stream in ("rates", "usage", "invoices"):
                run = self.run_cli("ingest", "--db", db, "--stream", stream, inputs / f"{stream}.jsonl")
                self.assertEqual(run.returncode, 0, run.stderr)
            a = self.run_cli("audit", "--db", db, "--out", root / "review", "--period", "2026-06")
            self.assertEqual(a.returncode, 0, a.stderr)
            self.assertEqual(json.loads((root / "review/report.json").read_text(encoding="utf-8"))["events_seen"], 21)

    def test_bad_source_file_fails_loudly_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "bad.jsonl"
            bad.write_text(json.dumps(next(events(1))) + '\n{"units":2,"units":3}\n',
                           encoding="utf-8")
            db = root / "ledger.sqlite"
            run = self.run_cli("ingest", "--db", db, "--stream", "usage", bad)
            self.assertEqual(run.returncode, 2)
            self.assertIn(b"repeated JSON field", run.stderr)
            with Store(db) as store:
                self.assertEqual(store.db.execute("SELECT count(*) FROM usage").fetchone()[0], 0)
