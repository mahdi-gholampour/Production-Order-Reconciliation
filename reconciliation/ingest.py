"""Transactional receipt capture, deduplication and source application."""

import hashlib

from .adapters import source_identity
from .cases import detect_quantities, open_case, order_keys, touch
from .projection import active_batches, candidate, completion, latest_approval, order_row, plans_at
from .validation import InvalidSource, canonical, is_token, time_key, validate


def _references(payload):
    values = (payload.get(key) for key in ("site_id", "order_id", "line_id"))
    return tuple(value if is_token(value) else None for value in values)


def _known_link(db, site, order, line):
    if site and order and order_row(db, (site, order)):
        return [(site, order, line or "")]
    return []


def _receipt(db, record, reference, seq_at):
    site, order, line = _references(reference)
    message = reference.get("message_id")
    message = message if is_token(message) else None
    timestamp = reference.get("occurred_at")
    # Keep an invalid timestamp string for audit when it is safe to store as text.
    if isinstance(timestamp, str):
        timestamp = timestamp.encode("utf-8", errors="backslashreplace").decode()
    else:
        timestamp = None
    canonical_text = None if record.error else canonical(record.payload)
    if canonical_text is None or message is None:
        digest_data = record.raw
    else:
        digest_data = canonical_text.encode("utf-8")
    digest = hashlib.sha256(digest_data).hexdigest()
    key = f"id:{message}" if message else canonical(["locator", record.file_name, record.line_number])
    prior = db.execute(
        """SELECT seq, outcome, rule FROM receipts
           WHERE source = ? AND dedupe_key = ? AND digest = ? AND replay_of IS NULL""",
        (record.source, key, digest),
    ).fetchone()
    seq = db.execute(
        """INSERT INTO receipts(source,message_id,site,order_id,line,dedupe_key,digest,raw,
           file_name,line_number,canonical,occurred_at,received_at,outcome,rule,replay_of)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (record.source, message, site, order, line, key, digest, record.raw, record.file_name,
         record.line_number, canonical_text, timestamp, seq_at,
         "replay" if prior else "received", prior["rule"] if prior else None,
         prior["seq"] if prior else None),
    ).lastrowid
    return seq, message, prior


def _outcome(db, seq, outcome, rule=None):
    db.execute("UPDATE receipts SET outcome = ?, rule = ? WHERE seq = ?", (outcome, rule, seq))


def _reject(db, seq, rule, detail, links, now, revision=None, *, identity=None):
    _outcome(db, seq, "quarantined", rule)
    observations = {"detail": detail, "evidence_receipt": seq}
    if identity is not None:
        observations["source_identity"] = identity
    open_case(db, rule, [seq], links, [seq], revision, observations, now)


def _reject_plan(db, plan, rule, detail, now):
    db.execute("UPDATE plans SET excluded = 1 WHERE receipt = ?", (plan["receipt"],))
    db.execute(
        """UPDATE receipts SET outcome = 'ineligible', rule = ? WHERE seq IN
           (SELECT receipt FROM batches WHERE plan = ? UNION SELECT receipt FROM completions WHERE plan = ?)""",
        (rule, plan["receipt"], plan["receipt"]),
    )
    link = plan["site"], plan["order_id"], plan["line"]
    _reject(db, plan["receipt"], rule, detail, [link], now, int(plan["revision"]))


ERP_ROSTER_FIELDS = {
    "period": "period",
    "line_count": "line_count",
    "product_id": "product",
    "material_id": "material",
}


def erp_roster_fields(payload):
    return {column: str(payload[field]) for field, column in ERP_ROSTER_FIELDS.items()}


def erp_roster_mismatches(plan, baseline):
    return {field for field, column in ERP_ROSTER_FIELDS.items() if plan[column] != baseline[column]}


def _activate(db, key, revision, now):
    activated = []
    baseline = {plan["line"]: plan for plan in plans_at(db, key, 1)} if revision else {}
    while True:
        roster = plans_at(db, key, revision + 1)
        if not roster or len(roster) != int(roster[0]["line_count"]):
            break
        revision += 1
        db.execute("UPDATE orders SET revision = ? WHERE site = ? AND order_id = ?",
                   (str(revision), *key))
        activated.extend(plan["receipt"] for plan in roster)
        db.executemany("UPDATE receipts SET outcome = 'applied' WHERE seq = ?",
                       [(plan["receipt"],) for plan in roster])
        if revision != 1:
            continue
        baseline = {plan["line"]: plan for plan in roster}
        staged = db.execute(
            "SELECT * FROM plans WHERE site = ? AND order_id = ? AND revision <> '1' AND excluded = 0",
            key,
        ).fetchall()
        for plan in staged:
            original = baseline.get(plan["line"])
            if original is None or erp_roster_mismatches(plan, original):
                _reject_plan(db, plan, "ERP_ROSTER_MISMATCH",
                             "Later ERP revisions must retain the original line roster, product, material and period.", now)
    return activated


def _erp(db, p, normalized, seq, now):
    key = p["site_id"], p["order_id"]
    revision = p["order_revision"]
    db.execute("INSERT OR IGNORE INTO orders(site,order_id) VALUES(?,?)", key)
    active = int(order_row(db, key)["revision"])
    roster = plans_at(db, key, revision)
    new = erp_roster_fields(p)
    if any(plan["line"] == p["line_id"] for plan in roster):
        raise InvalidSource("DUPLICATE_ERP_LINE", "A different source already supplies this ERP line and revision.")
    if active:
        original = next((row for row in plans_at(db, key, 1) if row["line"] == p["line_id"]), None)
        if original is None or erp_roster_mismatches(new, original):
            raise InvalidSource("ERP_ROSTER_MISMATCH",
                                "Later ERP revisions must retain the original line roster, product, material and period.")
    if roster and any(roster[0][field] != new[field] for field in ("period", "line_count")):
        raise InvalidSource("ERP_REVISION_INCONSISTENT", "ERP lines in one revision must agree on period and line count.")
    if len(roster) >= p["line_count"]:
        raise InvalidSource("ERP_ROSTER_MISMATCH", "This ERP line exceeds the declared roster size.")
    db.execute(
        """INSERT INTO plans(receipt,site,order_id,line,revision,line_count,period,product,material,good,input)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (seq, *key, p["line_id"], str(revision), new["line_count"], new["period"],
         new["product"], new["material"], normalized["good"], normalized["input"]),
    )
    _outcome(db, seq, "pending")
    return _activate(db, key, active, now)


def _referenced_plan(db, key, p):
    order = order_row(db, key)
    if not order:
        raise InvalidSource("UNKNOWN_ORDER", "No ERP order matches this site and order.")
    roster = plans_at(db, key, p["order_revision"])
    if not roster:
        raise InvalidSource("UNKNOWN_ORDER_REVISION", "No valid ERP roster refers to this revision.")
    plan = next((row for row in roster if row["line"] == p["line_id"]), None)
    if not plan:
        raise InvalidSource("UNKNOWN_LINE", "The ERP revision does not contain this line.")
    if p["product_id"] != plan["product"]:
        raise InvalidSource("PRODUCT_MISMATCH", "MES product does not match the referenced ERP line.")
    if p["event_type"] == "batch_actual" and p["material_id"] != plan["material"]:
        raise InvalidSource("MATERIAL_MISMATCH", "MES material does not match the referenced ERP line.")
    return plan


def _close(db, p, plan, close, seq, now):
    if close:
        raise InvalidSource("DUPLICATE_LINE_COMPLETION", "This ERP line revision already has a distinct valid MES completion.")
    db.execute("INSERT INTO completions VALUES(?,?)", (plan["receipt"], seq))
    for batch in active_batches(db, plan["receipt"]):
        if time_key(batch["occurred_at"]) > time_key(p["occurred_at"]):
            _outcome(db, batch["receipt"], "ineligible", "BATCH_AFTER_CLOSE")
            open_case(db, "BATCH_AFTER_CLOSE", [batch["receipt"], seq],
                      [(plan["site"], plan["order_id"], plan["line"])],
                      [batch["receipt"], seq], p["order_revision"],
                      {"detail": "Batch business time is later than the valid line close.",
                       "evidence_receipt": batch["receipt"]}, now)


def _batch(db, p, normalized, plan, close, seq, now):
    prior = next((row for row in active_batches(db, plan["receipt"]) if row["batch"] == p["batch_id"]), None)
    fact_revision = p["fact_revision"]
    if prior and fact_revision <= prior["fact_revision"]:
        raise InvalidSource("FACT_REVISION_CONFLICT", "A different source already recorded this batch fact revision.")
    if fact_revision != (prior["fact_revision"] + 1 if prior else 1):
        raise InvalidSource("INVALID_FACT_REVISION", "A batch fact must start at revision 1 and advance one revision at a time.")
    if prior and (p["supersedes_message_id"] != prior["message_id"]
                  or time_key(p["occurred_at"]) != time_key(prior["occurred_at"])):
        raise InvalidSource("INVALID_FACT_PREDECESSOR", "The correction must retain business time and name the immediate active predecessor.")
    if close and time_key(p["occurred_at"]) > time_key(close["occurred_at"]):
        raise InvalidSource("BATCH_AFTER_CLOSE", "Batch business time is later than the valid line close.")
    db.execute(
        """INSERT INTO batches(receipt,plan,batch,fact_revision,predecessor,good,scrap,consumed)
           VALUES(?,?,?,?,?,?,?,?)""",
        (seq, plan["receipt"], p["batch_id"], fact_revision, prior["receipt"] if prior else None,
         normalized["good"], normalized["scrap"], normalized["consumed"]),
    )
    if close and not prior and seq > close["seq"]:
        open_case(db, "LATE_BATCH", [seq], [(plan["site"], plan["order_id"], plan["line"])],
                  [seq, close["seq"]], p["order_revision"],
                  {"detail": "Eligible batch evidence arrived after its line completion.",
                   "evidence_receipt": seq}, now)


def _conflict(db, original, seq, current_links, now):
    links = current_links + _known_link(db, original["site"], original["order_id"], original["line"])
    _outcome(db, seq, "conflict", "MESSAGE_ID_CONFLICT")
    open_case(db, "MESSAGE_ID_CONFLICT", [seq], links, [original["seq"], seq], None,
              {"detail": "This source ID was reused with different content. The first receipt is retained.",
               "evidence_receipt": original["seq"]}, now)
    touch(db, order_keys(links))


def ingest_record(db, record, now):
    ref = record.references if record.error else record.payload
    ref = ref if isinstance(ref, dict) else {}
    seq, message, replay = _receipt(db, record, ref, now)
    if replay:
        return {"receipt": seq, "outcome": "replay", "rule": replay["rule"], "replay_of": replay["seq"]}
    site, order, line = _references(ref)
    key = site, order
    links = _known_link(db, site, order, line)
    if message:
        original = db.execute(
            """SELECT r.* FROM source_messages s JOIN receipts r ON r.seq = s.receipt
               WHERE s.source = ? AND s.message_id = ?""", (record.source, message)
        ).fetchone()
        if original:
            _conflict(db, original, seq, links, now)
            return {"receipt": seq, "outcome": "conflict", "rule": "MESSAGE_ID_CONFLICT"}
        db.execute("INSERT INTO source_messages VALUES(?,?,?)", (record.source, message, seq))
    prior = latest_approval(db, key) if links else None
    before = candidate(db, order_row(db, key))["signature"] if prior else None
    try:
        normalized = validate(record)
        p = record.payload
        if record.source == "ERP":
            applied = _erp(db, p, normalized, seq, now)
        else:
            plan = _referenced_plan(db, key, p)
            close = completion(db, plan["receipt"])
            if p["event_type"] == "line_complete":
                _close(db, p, plan, close, seq, now)
            else:
                _batch(db, p, normalized, plan, close, seq, now)
            _outcome(db, seq, "applied")
            applied = [seq]
    except InvalidSource as error:
        revision = ref.get("order_revision")
        revision = revision if type(revision) is int and revision > 0 else None
        _reject(db, seq, error.rule, str(error), links, now, revision,
                identity=source_identity(ref) if record.error else None)
        touch(db, order_keys(links))
        return {"receipt": seq, "outcome": "quarantined", "rule": error.rule}

    order_state = order_row(db, key)
    revision = int(order_state["revision"])
    detect_quantities(db, key, revision, now)
    if prior and candidate(db, order_state)["signature"] != before:
        open_case(db, "POST_APPROVAL_CHANGE", [seq], [(site, order, line or "")],
                  [seq, *applied], revision,
                  {"detail": f"Source evidence changed after settlement v{prior['version']}.",
                   "settlement_version": prior["version"], "evidence_receipt": seq}, now)
    if record.source == "ERP" or record.payload["order_revision"] == revision:
        touch(db, [key])
    elif db.execute("SELECT 1 FROM case_sources WHERE receipt = ?", (seq,)).fetchone():
        touch(db, [key])
    outcome = db.execute("SELECT outcome, rule FROM receipts WHERE seq = ?", (seq,)).fetchone()
    return {"receipt": seq, **dict(outcome)}
