# Production Order Reconciliation

Synthetic steel production orders, ERP–MES source lineage, and order-level settlement review. Order A is ready for approval after import. Order B has a good-output shortfall and a material-consumption variance.

## Run locally

Use Linux, Python 3.12 and SQLite from Python. The UI binds to loopback and uses named simulated reviewers. All data, decisions, evidence and policy values are synthetic.

```bash
export TZ=UTC PYTHONUTF8=1
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.lock
.venv/bin/python -m reconciliation --db .local/demo.sqlite3 demo-seed
.venv/bin/python -m reconciliation --db .local/demo.sqlite3 serve --host 127.0.0.1 --port 8000
```

Open [the local exception queue](http://127.0.0.1:8000/). Use **Orders → Order A**, verify its two batch records and choose **Settlement Supervisor Leila** with a decision reason. Order B shows its source evidence and the blocked approval gate. Use **Ctrl+C** in the server terminal to stop it. Restart with the same command and database path to continue reviewing. Run `demo-seed` again to record exact replays without changing cases, totals or settlements. To reset, stop the server and use a new database path with both commands, for example `.local/demo-reset.sqlite3`.

```bash
.venv/bin/python -m reconciliation --db .local/demo.sqlite3 ingest-erp reconciliation/fixtures/A/erp_order_lines.v1.csv
.venv/bin/python -m reconciliation --db .local/demo.sqlite3 ingest-mes reconciliation/fixtures/A/mes_events.v1.jsonl
.venv/bin/python -m reconciliation --db .local/demo.sqlite3 export-current --period 2026-11 --out .local/accepted_actual.v1.json
.venv/bin/python -m reconciliation --db .local/demo.sqlite3 export-settlement --site S1 --order A --version 1 --out .local/A-v1.historical.json
```

Each import reports receipt numbers and outcomes. Quarantine is a recorded outcome. A busy write returns exit code 75 and can be retried with the same input. A historical export requires the specified approval to exist. The demo fixes receipt times for its seed records. Normal imports and review actions use the gateway clock.

## Policy and design

`steel-demo-v1` accepts a good-output delta within ±2% of ERP planned good and a material-consumption delta within ±3% of ERP planned input, including equality. In integer grams, the comparisons are `100 × |G − P| ≤ 2 × P` and `100 × |U − M| ≤ 3 × M`. Scrap is an independent measurement. Each line needs a valid MES close and eligible batch evidence. A valid pending ERP revision, a failed rule or a linked unresolved case blocks settlement for the whole order. Changed accepted evidence is withheld from the current file while review and reapproval are pending.

The file adapters, validation, SQLite repository, candidate and review logic feed the same service used by the CLI and Flask. The app runs in one process with local CSS and loopback forms. The file contract supports future downstream consumption. Live ERP/MES connections, remote delivery, accounting, costing and formal authorization are outside this demo.

- [File contracts, case actions and trace](docs/contracts.md)
- [Acceptance matrix and audit commands](docs/verification.md)
- [Provenance and dependency licenses](docs/provenance.md)
