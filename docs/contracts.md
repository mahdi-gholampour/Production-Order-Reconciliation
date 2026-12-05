# File contracts and review

## ERP input

`erp_order_lines.v1.csv` uses strict UTF-8 and this ordered header. Each subsequent physical row carries one ERP line.

```csv
schema_version,source,message_id,site_id,order_id,line_id,order_revision,line_count,period,product_id,material_id,planned_good_value,planned_good_unit,planned_input_value,planned_input_unit,occurred_at
```

`schema_version` is integer 1 and `source` is `ERP`. The adapter parses decimal digits for revision and line count into positive integers. [ERP Draft 2020-12 schema](../reconciliation/contracts/erp_order_line.v1.schema.json)

A revision declares its full line count and one ERP period. The gateway stages valid rows and activates revision 1, followed by each complete consecutive revision. A higher pending revision holds the order. The first active roster fixes the lines, product, material and period. Later revisions can change planned quantities and need their own MES batch and close evidence. A row’s gateway file and physical line number remain available alongside the revision.

## MES input

`mes_events.v1.jsonl` contains one UTF-8 JSON object per physical line. The common fields are integer `schema_version=1`, `source=MES`, `message_id`, `event_type`, `site_id`, `order_id`, `line_id`, positive integer `order_revision`, `product_id`, and `occurred_at`. A strictly matched ERP line revision is required.

- `batch_actual` adds `batch_id`, `material_id`, positive integer `fact_revision`, `supersedes_message_id` and three independent quantity objects `good`, `scrap`, `consumed`, each with string `value` and `unit`. Revision 1 has a null predecessor. A correction has a fresh source ID, the next fact revision, the immediate active predecessor ID, the original business time and a non-blank `correction_reason`. [MES batch Draft 2020-12 schema](../reconciliation/contracts/mes_batch_actual.v1.schema.json)
- `line_complete` asserts completion for one line revision at its business time. A distinct second close is quarantined. An otherwise valid new batch with business time at or before close is late if its gateway receipt follows the close receipt. Any batch with business time after close is excluded, even when received first. [MES completion Draft 2020-12 schema](../reconciliation/contracts/mes_line_complete.v1.schema.json)

IDs are case-sensitive tokens matching `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. Use a real ERP period `YYYY-MM` and real UTC timestamps like `2026-11-18T08:10:00Z`. The gateway stores a UTC receipt timestamp and uses its persisted receipt sequence to determine arrival order.

Quantities use unsigned ordinary decimal strings, with up to 3 fractional digits for `kg` and up to 6 for `tonne`. One tonne is 1,000 kg. Each measurement is at most 1,000,000,000 kg and normalizes to exact integer grams. ERP plans must be positive, and MES measurements can be zero. The gateway enforces real dates, precision, quantity limits, reference matching and chronology alongside schema validation.

## Evidence and reviews

For a parseable source payload with a valid source ID, the SHA-256 digest covers compact, sorted-key, UTF-8 JSON of the canonical source fields. Units and quantity strings retain their original representations. For unparseable records the digest covers the raw record. When there is no usable ID, deduplication also uses the file and physical record number. Every receipt records its raw bytes, file location, business time where available, gateway time and outcome. Exact replays do not change the order generation or cases. A reused source ID retains the first receipt and holds each known order implicated by the conflicting attempt.

Cases progress from **Open → In Review → Resolved**. Production owns good-output, completion and lateness cases. Materials owns consumption cases, Integration owns source and contract cases, and the named supervisor owns settlement change review. Each transition retains the actor, UTC time, action, reason and observations.

- A quantity resolution requires within-bounds results and new validated ERP or contributing MES evidence on the active line. A new violation after a resolution opens a new case with its own observations.
- A late batch or post-approval change requires acknowledgment with its receipt and a reason. The changed candidate needs explicit reapproval.
- A duplicate-ID conflict requires retaining the first receipt and explicitly rejecting the attempted reuse. Reviewers can discard an already excluded receipt or name a validated replacement with a fresh ID. A linked quarantine or conflict hold can clear back to the same approved version when its effective lineage is unchanged.
- Approval is per order in one write transaction. The submitted generation must match the current order, every line must pass, and the named supervisor must give a reason. Review and approval store committed requests by operation and idempotency key. Repeat the same key with the same command to recover the result. A conflicting command or fresh key with an expired generation fails.

## Accepted actuals

`accepted_actual.v1.json` is a deterministic UTF-8 period snapshot. The root has `schema_version=1`, `export_kind`, `period`, and `rows`. Rows are sorted by site, order and line, and batch IDs within a row are sorted. Each row gives the plan and all three actuals in canonical kg strings with exactly three decimal places, source lineage, rule and ERP revisions, decision ID and settlement version. [Accepted actual Draft 2020-12 schema](../reconciliation/contracts/accepted_actual.v1.schema.json)

A downstream consumer replaces its period view with a `current` file, including an empty `rows` array. The export only includes the latest eligible settlement for an order, across all its lines. `historical_settlement` selects one order and one version for audit evidence. The lineage key is `(site_id, order_id, line_id, settlement_version)`. Files use a consistent SQLite read transaction and replace the output path atomically after serialization.

## Trace example

Site S1, order A, line 10 uses ERP plan `ERP:ERP-A-1-10` and MES completion `MES:A-CLOSE`. `MES:A1` occurred at 08:10 UTC and was received at 08:11 UTC on 2026-11-18. Its good output of 0.600125 tonne contributes 600.125 kg. `MES:A2` contributes 384.875 kg. These batches give 985.000 kg good output, 30.000 kg scrap and 1040.000 kg consumed. The signed good-output and consumption deltas are −15.000 kg and −10.000 kg. Open the order’s source receipts to verify both times and the unmodified payloads. Its first approval stores the complete tuple and exact source IDs under settlement v1 and its decision ID. [Literal inputs and expected export](../reconciliation/fixtures/A/)
