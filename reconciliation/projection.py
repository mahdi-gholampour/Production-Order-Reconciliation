"""Order candidate projection and the synthetic settlement policy."""

import hashlib
import json

from .validation import canonical, time_key


GOOD_SHORTFALL = "GOOD_OUTPUT_SHORTFALL"
GOOD_EXCESS = "GOOD_OUTPUT_EXCESS"
INPUT_VARIANCE = "INPUT_CONSUMPTION_VARIANCE"
QUANTITY_RULES = {GOOD_SHORTFALL, GOOD_EXCESS, INPUT_VARIANCE}


def order_row(db, key):
    return db.execute(
        "SELECT * FROM orders WHERE site = ? AND order_id = ?", key
    ).fetchone()


def plans_at(db, key, revision):
    return db.execute(
        """SELECT p.*, r.message_id FROM plans p JOIN receipts r ON r.seq = p.receipt
           WHERE p.site = ? AND p.order_id = ? AND p.revision = ? AND p.excluded = 0
           ORDER BY p.line""",
        (*key, str(revision)),
    ).fetchall()


def active_batches(db, plan):
    return db.execute(
        """SELECT b.*, r.message_id, r.occurred_at FROM batches b
           JOIN receipts r ON r.seq = b.receipt
           WHERE b.plan = ? AND NOT EXISTS
               (SELECT 1 FROM batches newer WHERE newer.predecessor = b.receipt)
           ORDER BY r.message_id""",
        (plan,),
    ).fetchall()


def completion(db, plan):
    return db.execute(
        """SELECT r.* FROM completions c JOIN receipts r ON r.seq = c.receipt
           WHERE c.plan = ?""",
        (plan,),
    ).fetchone()


def within_bounds(delta, target, percent):
    return abs(delta) * 100 <= target * percent


def violations(line):
    if not line["close"] or not line["batches"]:
        return []
    found = []
    good_delta = line["good_delta"]
    if not within_bounds(good_delta, line["plan"]["good"], 2):
        found.append(GOOD_SHORTFALL if good_delta < 0 else GOOD_EXCESS)
    if not within_bounds(line["input_delta"], line["plan"]["input"], 3):
        found.append(INPUT_VARIANCE)
    return found


def line_projection(db, plan):
    close = completion(db, plan["receipt"])
    batches = active_batches(db, plan["receipt"])
    eligible, excluded = [], []
    for batch in batches:
        target = eligible
        if close and time_key(batch["occurred_at"]) > time_key(close["occurred_at"]):
            target = excluded
        target.append(dict(batch))
    actuals = {
        field: sum(batch[field] for batch in eligible) if eligible else None
        for field in ("good", "scrap", "consumed")
    }
    line = {
        "plan": dict(plan),
        "close": dict(close) if close else None,
        "batches": eligible,
        "excluded": excluded,
        **actuals,
        "good_delta": actuals["good"] - plan["good"] if eligible else None,
        "input_delta": actuals["consumed"] - plan["input"] if eligible else None,
    }
    line["violations"] = violations(line)
    return line


def case_ids_for(db, key, *, unresolved=False):
    return [
        row["id"] for row in db.execute(
            """SELECT DISTINCT c.id FROM case_orders link JOIN cases c ON c.id = link.case_id
               WHERE link.site = ? AND link.order_id = ? AND (? = 0 OR c.state <> 'RESOLVED')
               ORDER BY c.id""",
            (*key, unresolved),
        )
    ]


def latest_approval(db, key):
    return db.execute(
        """SELECT * FROM approvals WHERE site = ? AND order_id = ?
           ORDER BY version DESC LIMIT 1""", key
    ).fetchone()


def settled_rows(db, settlement_id):
    return [
        json.loads(row["payload"]) for row in db.execute(
            "SELECT payload FROM settlement_rows WHERE settlement_id = ? ORDER BY line",
            (settlement_id,),
        )
    ]


def candidate(db, order):
    key = order["site"], order["order_id"]
    revision = int(order["revision"])
    lines = [line_projection(db, plan) for plan in plans_at(db, key, revision)]
    pending = sorted({
        int(row["revision"]) for row in db.execute(
            """SELECT DISTINCT revision FROM plans
               WHERE site = ? AND order_id = ? AND excluded = 0""", key
        ) if int(row["revision"]) > revision
    })
    fingerprints = [
        [line["plan"]["receipt"], line["close"]["seq"] if line["close"] else None,
         [batch["receipt"] for batch in line["batches"]]]
        for line in lines
    ]
    signature = hashlib.sha256(canonical(fingerprints).encode()).hexdigest()
    blockers = case_ids_for(db, key, unresolved=True)
    gaps = []
    if not lines:
        gaps.append("Awaiting the complete ERP revision 1 roster.")
    if pending:
        values = ", ".join(map(str, pending))
        gaps.append(f"Awaiting activation of pending ERP revision(s) {values}.")
    for line in lines:
        line_id = line["plan"]["line"]
        if not line["close"]:
            gaps.append(f"Line {line_id} needs a MES completion.")
        if not line["batches"]:
            gaps.append(f"Line {line_id} needs eligible batch evidence.")
        if line["violations"]:
            gaps.append(f"Line {line_id} has quantities outside the policy limits.")
    if blockers:
        gaps.append(f"{len(blockers)} linked case(s) require resolution.")
    last = latest_approval(db, key)
    accepted = bool(last and last["signature"] == signature and not gaps)
    return {
        **dict(order),
        "revision": revision,
        "lines": lines,
        "pending": pending,
        "blockers": blockers,
        "gaps": gaps,
        "signature": signature,
        "accepted": accepted,
        "ready": not gaps and not accepted,
        "prior": dict(last) if last else None,
    }
