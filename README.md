# Production Order Reconciliation

Review a steel production order before accepting it for period settlement. Production and materials reviewers compare ERP plans with eligible MES events, trace variances to the source records, and send an eligible order to a settlement supervisor for a versioned decision.

[See the 32-second walkthrough](#from-import-to-settlement) · [Approved JSON](docs/showcase/accepted_actual.v1.json) · [Contracts and source lineage](docs/contracts.md)

**Order A is eligible. Order B stays blocked.** In the same synthetic November 2026 run, B is **30 kg short** on good output against a **20 kg** limit, and **35 kg over** on consumption against a **31.5 kg** limit.

[A before approval](docs/showcase/order-a-eligible.webp) · [B blocked on desktop](docs/showcase/order-b-blocked.webp) · [B blocked on mobile](docs/showcase/order-b-blocked-mobile.webp) · [A approved on mobile](docs/showcase/order-a-accepted-mobile.webp)

![Actual exception queue showing both Order B cases, their observed and planned values, signed differences and policy limits](docs/showcase/queue-hero.webp)

*Chromium capture on public commit `ae11895`, using the checked-in A and B fixtures and the synthetic steel-demo-v1 policy. [Full capture](docs/showcase/queue.webp) · [Mobile queue](docs/showcase/queue-mobile.webp)*

## From import to settlement

![Edited sequence of CLI import results and seven real browser states, from the exception queue to an eligible order, a blocked order and the approved export](docs/showcase/settlement-walkthrough.gif)

*The 32-second GIF is an edited sequence of seven real Chromium states and an illustrated summary of actual CLI import receipts from the same run.* [Chapter captions](docs/showcase/settlement-walkthrough.gif.chapters.json)

1. **Import.** Load the [ERP plan for A](reconciliation/fixtures/A/erp_order_lines.v1.csv) and [MES batch events](reconciliation/fixtures/A/mes_events.v1.jsonl), then the corresponding [ERP](reconciliation/fixtures/B/erp_order_lines.v1.csv) and [MES](reconciliation/fixtures/B/mes_events.v1.jsonl) evidence for B. [Import receipt summary](docs/showcase/input-receipts.webp) · [Raw receipts and hashes](docs/showcase/execution.json).
2. **Compare.** [A is ready for approval](docs/showcase/order-a-eligible.webp). [B is blocked](docs/showcase/order-b-blocked-mobile.webp) with two open cases. Review the [original MES B1 receipt](docs/showcase/mes-b1.webp) and [A1's mixed-unit source](docs/showcase/mes-a1.webp).
3. **Decide.** The simulated settlement supervisor logs a reason for accepting A. [Decision form](docs/showcase/controlled-decision.webp) · [Accepted v1](docs/showcase/order-a-accepted.webp) · [Export screen](docs/showcase/export-period.webp).
4. **Export.** Download [`accepted_actual.v1.json`](docs/showcase/accepted_actual.v1.json). A v1 includes **985.000 kg good**, **30.000 kg scrap** and **1040.000 kg consumed**. It names ERP-A-1-10, A1, A2 and A-CLOSE. B is absent. Browser and CLI exports were byte-identical within this run.

### Separate release evidence

The earlier [independent acceptance captures](docs/demo-evidence.md) use additional evidence after the initial decisions at `fcbd1f1`. [A v2 after late MES evidence](docs/desktop-settlement.webp) has **995.000 kg** good output. [B after a corrective receipt](docs/mobile-correction.webp) has **993.000 kg** good output. Those are separate scenarios. The walkthrough above ends with A v1 and B still blocked.

## Engineering boundaries

This AI-assisted product was prepared for Mohammad Mahdi Gholampour’s portfolio. The walkthrough and browser/CLI comparison were performed in the Work/Codex evaluation. The product uses synthetic steel records, named simulated roles and versioned interchange files. It demonstrates data lineage and a controlled settlement contract. Live ERP/MES connections, actual financial posting, real operating policies and plant deployment are outside the demonstrated scope. [Project origin and component attribution](docs/provenance.md).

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
