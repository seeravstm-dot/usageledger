# UsageLedger

An offline demo that reconciles immutable metering events, rate revisions and exported SaaS invoice lines. It exposes unbilled usage, rate drift, unexpected extra charges and unmatched invoice lines, with traceable stable IDs and rate revisions. It neither changes invoices nor calls an external API.

```sh
python -m usageledger demo --out local-report
python -m unittest discover -s tests -v
python -m usageledger benchmark --events 300000
```

Open `local-report/index.html` in a browser. The full evidence is in `local-report/report.json`. The checked single-machine synthetic run is [recorded here](../benchmarks/local-300k.json). These are deliberately injected discrepancies, not a real customer's losses. Amounts are integer minor units and separate by currency. Distinct invoice lines for one event are review signals, not a definitive duplicate-charge determination.

For a production design, replace one-to-one mappings with billing-period/group adapters where necessary, record immutable input snapshot identities, handle credits/tax/proration and formalize review. No production credentials, integrations, security guarantees or client deployment are included.
