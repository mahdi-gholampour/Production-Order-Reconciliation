"""Shared application service for file delivery and simulated review."""

import json
import os
import tempfile
from pathlib import Path
from uuid import uuid4

from .adapters import erp_records, mes_records, recover_mes_references, source_identity
from .cases import (
    ACKNOWLEDGMENTS, ROLES, cases_for, get_case, quantity_observation,
    resolution_options, touch, transition,
)
from .ingest import erp_roster_fields, erp_roster_mismatches, ingest_record
from .projection import (
    INPUT_VARIANCE, QUANTITY_RULES, candidate, order_row, plans_at,
    settled_rows, within_bounds,
)
from .repository import ReconciliationError, Repository
from .validation import RULE_VERSION, VALIDATORS, canonical, clock_utc, is_token, kg, time_key, valid_period


def _sqlite_id(value):
    return type(value) is int and 0 < value < 2**63


def _receipt(db, seq):
    if not _sqlite_id(seq):
        return None
    return db.execute("SELECT * FROM receipts WHERE seq = ?", (seq,)).fetchone()


def _inspect_receipt(db, row):
    return {
        **dict(row),
        "order_exists": order_row(db, (row["site"], row["order_id"])) is not None,
        "raw": row["raw"].decode("utf-8", errors="backslashreplace"),
        "canonical": json.dumps(json.loads(row["canonical"]), ensure_ascii=False,
                                sort_keys=True, indent=2) if row["canonical"] is not None else None,
    }


def _line_settlement(line, approval):
    plan = line["plan"]
    return {
        "site_id": plan["site"],
        "order_id": plan["order_id"],
        "line_id": plan["line"],
        "product_id": plan["product"],
        "material_id": plan["material"],
        "order_revision": int(plan["revision"]),
        "settlement_id": approval["settlement_id"],
        "settlement_version": approval["version"],
        "rule_version": RULE_VERSION,
        "unit": "kg",
        "planned_good_kg": kg(plan["good"]),
        "planned_input_kg": kg(plan["input"]),
        "good_kg": kg(line["good"]),
        "scrap_kg": kg(line["scrap"]),
        "consumed_kg": kg(line["consumed"]),
        "approved_at": approval["approved_at"],
        "decision_id": approval["decision_id"],
        "erp_message_id": plan["message_id"],
        "mes_line_complete_message_id": line["close"]["message_id"],
        "mes_batch_message_ids": sorted(batch["message_id"] for batch in line["batches"]),
    }


def _quantity_resolution(db, item, evidence):
    link = item["links"][0]
    state = candidate(db, order_row(db, (link["site"], link["order_id"])))
    line = next((line for line in state["lines"] if line["plan"]["line"] == link["line"]), None)
    if not line or not line["close"] or not line["batches"]:
        raise ReconciliationError("The active line needs valid completion and eligible batch evidence.")
    material = item["rule"] == INPUT_VARIANCE
    delta = line["input_delta"] if material else line["good_delta"]
    planned = line["plan"]["input" if material else "good"]
    if not within_bounds(delta, planned, 3 if material else 2):
        raise ReconciliationError("The active quantity still violates the policy limit.")
    original_ids = {row["seq"] for row in item["sources"]}
    effective_ids = {line["plan"]["receipt"], *(batch["receipt"] for batch in line["batches"])}
    if not evidence or evidence["seq"] not in (effective_ids - original_ids):
        raise ReconciliationError("Select new active ERP or MES evidence that corrected the quantity.")
    return quantity_observation(line, item["rule"]) | {
        "detail": "Validated corrective evidence brought the active quantity within policy."
    }


def _replacement_identity(target, observations):
    if target["canonical"]:
        return source_identity(json.loads(target["canonical"]))
    if "source_identity" in observations:
        return observations["source_identity"].copy()
    if target["source"] == "MES":
        return source_identity(recover_mes_references(target["raw"]))
    return {}


def _roster_replacement_changes(db, target, original, replacement):
    key = original["site_id"], original["order_id"]
    order = order_row(db, key)
    if not order or int(order["revision"]) < 1:
        raise ReconciliationError("The authoritative ERP roster has not been established for this order.")
    roster = {plan["line"]: plan for plan in plans_at(db, key, 1)}
    old_line = original["line_id"]
    new_line = replacement["line_id"]
    if old_line in roster and new_line != old_line:
        raise ReconciliationError("The corrective source must match line_id.")
    baseline = roster.get(new_line)
    if baseline is None:
        raise ReconciliationError("The corrective source must reference a line in the authoritative ERP roster.")

    if target["source"] == "MES":
        return {"line_id", "product_id", "material_id"} if old_line not in roster else set()
    if not target["canonical"]:
        raise ReconciliationError("The excluded ERP receipt lacks the original roster attributes.")
    if erp_roster_mismatches(erp_roster_fields(replacement), baseline):
        raise ReconciliationError("The corrective ERP source must match the authoritative roster attributes.")
    rejected = erp_roster_fields(json.loads(target["canonical"]))
    allowed = erp_roster_mismatches(rejected, baseline)
    if old_line not in roster:
        allowed.add("line_id")
    return allowed


def _replacement_resolution(db, target, evidence, observations):
    if (not evidence or evidence["outcome"] != "applied" or evidence["source"] != target["source"]
            or evidence["seq"] <= target["seq"]):
        raise ReconciliationError("Select a later, validated replacement receipt from the same source.")
    original = _replacement_identity(target, observations)
    replacement = json.loads(evidence["canonical"])
    coordinates = ("site_id", "order_id", "line_id")
    if any(not original.get(field) for field in coordinates):
        raise ReconciliationError("The excluded receipt has insufficient source identity for a validated correction.")
    if target["source"] == "MES" and not (
        original.get("batch_id") or original.get("event_type") == "line_complete"
    ):
        raise ReconciliationError("The excluded MES receipt lacks a batch or completion identity.")
    for field in ("order_revision", "fact_revision", "event_type", "batch_id"):
        if field in original and original[field] is None:
            raise ReconciliationError(f"The excluded receipt has ambiguous {field} identity.")
    rule = target["rule"]
    if "order_revision" not in original:
        # A missing revision can be recovered only from a single prior line revision.
        prior_revisions = db.execute(
            """SELECT DISTINCT revision FROM plans
               WHERE site = ? AND order_id = ? AND line = ? AND receipt < ?
               LIMIT 2""",
            (*[original[field] for field in coordinates], target["seq"]),
        ).fetchall()
        if len(prior_revisions) != 1:
            raise ReconciliationError("The excluded receipt has insufficient order_revision identity for a validated correction.")
        original["order_revision"] = int(prior_revisions[0]["revision"])
    changeable = {"PRODUCT_MISMATCH": {"product_id"}, "MATERIAL_MISMATCH": {"material_id"}}
    allowed_changes = changeable.get(rule, set())
    if (target["source"], rule) in (("ERP", "ERP_ROSTER_MISMATCH"), ("MES", "UNKNOWN_LINE")):
        allowed_changes = _roster_replacement_changes(db, target, original, replacement)
    for field, value in original.items():
        if value is None or field in allowed_changes:
            continue
        if value != replacement.get(field):
            raise ReconciliationError(f"The corrective source must match {field}.")
    if target["message_id"] == evidence["message_id"]:
        raise ReconciliationError("A replacement must use a fresh source message ID.")


def _resolution(db, item, action, evidence):
    rule = item["rule"]
    if action not in resolution_options(rule):
        raise ReconciliationError("This resolution action does not apply to the case.")
    if rule in QUANTITY_RULES:
        return _quantity_resolution(db, item, evidence)
    target_seq = item["observations"]["evidence_receipt"]
    target = _receipt(db, target_seq)
    if action == "correct":
        _replacement_resolution(db, target, evidence, item["observations"])
    elif not evidence or evidence["seq"] != target_seq:
        raise ReconciliationError("Select the source receipt identified by this case.")
    elif action == "discard" and target["outcome"] not in ("quarantined", "ineligible"):
        raise ReconciliationError("Only a previously excluded receipt can be discarded.")
    return item["observations"]


class Reconciliation:
    def __init__(self, path, *, clock=clock_utc, busy_ms=2000, before_snapshot=None):
        self.repository = Repository(path, busy_ms=busy_ms)
        self.clock = clock
        self.before_snapshot = before_snapshot

    def _now(self):
        value = self.clock()
        time_key(value)
        return value

    def ingest(self, record, *, clock=None):
        with self.repository.transaction(write=True) as db:
            now = self._now() if clock is None else clock()
            time_key(now)
            return ingest_record(db, record, now)

    def import_file(self, source, path):
        adapter = {"ERP": erp_records, "MES": mes_records}[source]
        return [self.ingest(record) for record in adapter(path)]

    def demo_seed(self):
        fixture_root = Path(__file__).with_name("fixtures")
        results = []
        for source, adapter, file_name, minute in (
            ("ERP", erp_records, "erp_order_lines.v1.csv", {"A": [0], "B": [1]}),
            ("MES", mes_records, "mes_events.v1.jsonl", {"A": [11, 21, 31], "B": [33, 34]}),
        ):
            for order, times in minute.items():
                records = adapter(fixture_root / order / file_name)
                for record, value in zip(records, times, strict=True):
                    results.append(self.ingest(record, clock=lambda: f"2026-11-18T08:{value:02}:00Z"))
        return results

    def _command(self, operation, key, command, apply):
        if not is_token(key):
            raise ReconciliationError("Use a nonempty idempotency key with at most 64 token characters.")
        serialized = canonical(command)
        with self.repository.transaction(write=True) as db:
            stored = db.execute(
                "SELECT command,result FROM commands WHERE operation = ? AND key = ?", (operation, key)
            ).fetchone()
            if stored:
                if stored["command"] != serialized:
                    raise ReconciliationError("This idempotency key belongs to a different command.")
                return json.loads(stored["result"])
            result = apply(db)
            db.execute("INSERT INTO commands VALUES(?,?,?,?)", (operation, key, serialized, canonical(result)))
            return result

    def approve(self, site, order, *, generation, actor, reason, key):
        command = {"site": site, "order": order, "generation": generation, "actor": actor, "reason": reason}

        def apply(db):
            row = order_row(db, (site, order))
            if not row:
                raise ReconciliationError("Unknown order.")
            if type(generation) is not int or row["generation"] != generation:
                raise ReconciliationError("Stale candidate generation. Refresh the order and review the current evidence.")
            if actor != ROLES["Settlement"] or not isinstance(reason, str) or not reason.strip():
                raise ReconciliationError("Approval requires the named Settlement Supervisor and a reason.")
            state = candidate(db, row)
            if state["gaps"]:
                raise ReconciliationError("Approval blocked. " + " ".join(state["gaps"]))
            if state["accepted"]:
                raise ReconciliationError("This candidate already has a current accepted settlement.")
            approval = {
                "settlement_id": f"SET-{uuid4().hex}",
                "decision_id": f"DEC-{uuid4().hex}",
                "version": state["prior"]["version"] + 1 if state["prior"] else 1,
                "approved_at": self._now(),
            }
            db.execute(
                """INSERT INTO approvals(settlement_id,site,order_id,version,period,signature,
                   generation,decision_id,actor,approved_at,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (approval["settlement_id"], site, order, approval["version"],
                 state["lines"][0]["plan"]["period"], state["signature"], generation,
                 approval["decision_id"], actor, approval["approved_at"], reason.strip()),
            )
            if self.before_snapshot:
                self.before_snapshot()
            db.executemany(
                "INSERT INTO settlement_rows VALUES(?,?,?)",
                [(approval["settlement_id"], line["plan"]["line"], canonical(_line_settlement(line, approval)))
                 for line in state["lines"]],
            )
            touch(db, [(site, order)])
            return approval

        return self._command("approve", key, command, apply)

    def review(self, case_id, *, token, actor, action, reason, key, evidence=None):
        command = {"case_id": case_id, "token": token, "actor": actor, "action": action,
                   "reason": reason, "evidence": evidence}

        def apply(db):
            if not _sqlite_id(case_id):
                raise ReconciliationError("Unknown case.")
            item = get_case(db, case_id)
            if not item:
                raise ReconciliationError("Unknown case.")
            if token != item["token"]:
                raise ReconciliationError("Stale review generation. Refresh the case and review the current evidence.")
            if actor != ROLES[item["owner"]] or not isinstance(reason, str) or not reason.strip():
                raise ReconciliationError("Review requires the named case owner and a reason.")
            if action == "start" and item["state"] == "OPEN" and evidence is None:
                state, observed = "IN_REVIEW", item["observations"]
            elif action != "start" and item["state"] == "IN_REVIEW":
                state = "RESOLVED"
                observed = _resolution(db, item, action, _receipt(db, evidence) if evidence is not None else None)
            else:
                raise ReconciliationError("Start an open case before recording its resolution.")
            at = self._now()
            transition(db, case_id, state, actor, at, action, reason.strip(), observed, evidence)
            touch(db, [(link["site"], link["order_id"]) for link in item["links"]])
            return {"case_id": case_id, "state": state, "at": at}

        return self._command("review", key, command, apply)

    def orders(self):
        with self.repository.transaction() as db:
            return [candidate(db, row) for row in db.execute("SELECT * FROM orders ORDER BY site,order_id")]

    def queue(self):
        with self.repository.transaction() as db:
            return [get_case(db, row["id"]) for row in db.execute(
                "SELECT id FROM cases ORDER BY state = 'RESOLVED', id DESC"
            )]

    def order(self, site, order):
        key = site, order
        with self.repository.transaction() as db:
            row = order_row(db, key)
            if not row:
                return None
            state = candidate(db, row)
            state["cases"] = cases_for(db, key)
            state["receipts"] = [dict(receipt) for receipt in db.execute(
                """SELECT seq,source,message_id,line,occurred_at,received_at,outcome,rule,replay_of
                   FROM receipts WHERE site = ? AND order_id = ? ORDER BY seq""", key
            )]
            state["settlements"] = [dict(approval) for approval in db.execute(
                "SELECT * FROM approvals WHERE site = ? AND order_id = ? ORDER BY version DESC", key
            )]
            state["prior_rows"] = settled_rows(db, state["prior"]["settlement_id"]) if state["prior"] else []
            return state

    def case(self, case_id):
        if not _sqlite_id(case_id):
            return None
        with self.repository.transaction() as db:
            item = get_case(db, case_id)
            if item:
                item["options"] = resolution_options(item["rule"])
                item["evidence_receipts"] = self._evidence_choices(db, item)
            return item

    @staticmethod
    def _evidence_choices(db, item):
        target = item["observations"].get("evidence_receipt")
        if item["rule"] in ACKNOWLEDGMENTS or item["rule"] == "MESSAGE_ID_CONFLICT":
            choices = [_receipt(db, target)]
        else:
            choices = list(db.execute(
                """SELECT r.* FROM receipts r WHERE r.outcome = 'applied' AND
                   (NOT EXISTS (SELECT 1 FROM case_orders WHERE case_id = ?) OR
                    EXISTS (SELECT 1 FROM case_orders WHERE case_id = ? AND site = r.site AND order_id = r.order_id))
                   ORDER BY r.seq DESC""", (item["id"], item["id"])
            ))
            if target:
                choices.insert(0, _receipt(db, target))
        return [dict(choice) for choice in choices]

    def source(self, seq):
        with self.repository.transaction() as db:
            row = _receipt(db, seq)
            return _inspect_receipt(db, row) if row else None

    def source_by_message(self, source, message_id):
        with self.repository.transaction() as db:
            row = db.execute(
                """SELECT r.* FROM source_messages s JOIN receipts r ON r.seq = s.receipt
                   WHERE s.source = ? AND s.message_id = ?""", (source, message_id)
            ).fetchone()
            return _inspect_receipt(db, row) if row else None

    def settlement(self, site, order, version):
        if not _sqlite_id(version):
            return None
        with self.repository.transaction() as db:
            item = db.execute(
                "SELECT * FROM approvals WHERE site = ? AND order_id = ? AND version = ?",
                (site, order, version),
            ).fetchone()
            if not item:
                return None
            return {**dict(item), "rows": settled_rows(db, item["settlement_id"])}

    def export_current(self, period):
        if not valid_period(period):
            raise ReconciliationError("Use a valid YYYY-MM export period.")
        with self.repository.transaction() as db:
            rows = []
            for item in db.execute(
                "SELECT DISTINCT site,order_id FROM approvals WHERE period = ? ORDER BY site,order_id", (period,)
            ):
                key = item["site"], item["order_id"]
                state = candidate(db, order_row(db, key))
                if state["accepted"] and state["prior"]["period"] == period:
                    rows.extend(settled_rows(db, state["prior"]["settlement_id"]))
            return _export("current", period, rows)

    def export_settlement(self, site, order, version):
        item = self.settlement(site, order, version)
        if not item:
            raise ReconciliationError("Unknown settlement version for that order.")
        return _export("historical_settlement", item["period"], item["rows"])


def _export(kind, period, rows):
    content = {"schema_version": 1, "export_kind": kind, "period": period, "rows": rows}
    VALIDATORS["export"].validate(content)
    return (canonical(content) + "\n").encode("utf-8")


def write_export(path, data):
    destination = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=f".{destination.name}.",
                                         delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
