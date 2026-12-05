# Verification and private audit

## Reproduce the checks

From the repository root, install [the locked environment](../README.md#run-locally). Run the application and CLI tests with:

```bash
.venv/bin/python -m pip check
RECONCILIATION_EVIDENCE_DIR=.local/evidence .venv/bin/python -m pytest -q -s
```

The browser harness tries a verified `RECONCILIATION_BROWSER_EXECUTABLE` when supplied, then Playwright-managed Chromium, then a working `chromium` on PATH. It records the binary version, commit and viewport in `desktop-evidence.json` and `mobile-evidence.json` with the PNG filenames. Each browser run creates a fresh database through the CLI, exercises the loopback app and verifies the downloaded file matches CLI bytes. For a manually reset demo, stop the server and choose a new database file as described in the README.

GitHub Actions uses Python 3.12 and Playwright-managed Chromium on Linux. Push and pull request runs install the development lock, run the complete suite and upload browser evidence named for the tested commit. Check the run and its artifact in the private repository before completing the independent audit. [Workflow](../.github/workflows/verify.yml)

The Cloud installation script is [scripts/cloud-install.sh](../scripts/cloud-install.sh). It uses the checked-in lock, the configured Chromium override or an installed system Chromium, and downloads Chromium when needed. Hosted CI installs browser OS dependencies as part of the Playwright setup.

The configured Cloud machine passed all 56 tests with Python 3.12.14 and Chromium 156.0.8078.79 on PATH. The hosted workflow records its own result and browser version for each pushed commit.

## Acceptance matrix

| Fixture | Verified outcome in the local suite |
| --- | --- |
| A · Mixed units | Ready before approval, empty current export, then one v1 row with fixed quantities, timestamps and lineage. |
| B · Independent violations | Production and Materials cases with fixed signed deltas, no approval, refusal to resolve an active violation. |
| C · Quarantine | Invalid units, references, versions and malformed records get explicit outcomes, assigned or global cases, and no rejected quantity or replacement becomes active. |
| D · Replay and conflict | Key order does not change A1’s identity, conflict holds are idempotent and can link two orders, historical bytes stay fixed, and acknowledged unchanged lineage restores the same approval. |
| E · Late evidence | A late admissible batch withholds current A until acknowledgment and v2 approval. A batch that occurred after completion is ineligible regardless of arrival order. |
| F · Correction | A valid replacement supersedes B1, both issues resolve with evidence, approval follows, and a recurring violation creates a new case. |
| G · Revision isolation | Two lines settle atomically. Partial and reordered ERP revisions are staged, old MES facts stay with their revision, and historical bytes are stable. |
| H · Precision and bounds | All equalities pass, a one-gram breach raises its rule, exact mixed-unit scales are enforced and true zero scrap exports as `0.000`. |
| I · Durability and concurrency | Contending receipts and corrections, idempotent review and approval, stale generations, retryable lock contention, injected rollback and a separate process reading committed decisions and byte-identical history. |
| J · Clean app and browser | Headless Chromium traces A and B in 1440×900 and 390×844, approves A, verifies the downloaded quantities, and observes HTTP 409 for B with B omitted from current export. |

## Work audit corrections

The four defects were reproduced against `fd5a3d774662f1034ced51a42752d2fdbc160016`. The corrective suite adds 21 cases and keeps the original 56. The full local run passed with Chromium 156.0.8078.79 on PATH at 1440×900 and 390×844.

| Finding | Regression coverage |
| --- | --- |
| X1 | Invalid UTF-8 keeps the original bytes and uses only unambiguous top-level identifiers for quarantine linkage. A known order is held with unchanged quantities and byte-identical history. Ambiguity, unknown orders, nested IDs and replay are covered. |
| X2 | Correction rejects evidence from another line, batch, event type or revision without a state change. Matching replacements and the documented invalid-line corrections succeed. Ambiguous or insufficient identity requires an eligible discard. |
| X3 | The CLI quarantines a 131,073-digit CSV field. The independent next row is applied with a valid header and receives a controlled quarantine when the header is invalid. |
| X4 | The receipt back link returns HTTP 200 for both the Exceptions fallback and an existing order. |
