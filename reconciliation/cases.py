"""Append-only case observations, routing and state transitions."""

import json

from .projection import INPUT_VARIANCE, QUANTITY_RULES, case_ids_for, line_projection, plans_at
from .validation import canonical


ROLES = {
    "Production": "Production Reviewer Sara",
    "Materials": "Materials Reviewer Nima",
    "Integration": "Integration Reviewer Mina",
    "Settlement": "Settlement Supervisor Leila",
}
PRODUCTION_RULES = {
    "GOOD_OUTPUT_SHORTFALL", "GOOD_OUTPUT_EXCESS", "LATE_BATCH",
    "BATCH_AFTER_CLOSE", "DUPLICATE_LINE_COMPLETION",
}
ACKNOWLEDGMENTS = {"LATE_BATCH", "POST_APPROVAL_CHANGE"}
RESOLUTION_LABELS = {
    "correct": "Resolve with a validated corrective source",
    "acknowledge": "Acknowledge this change and its evidence",
    "retain_original": "Retain the original and reject the conflicting attempt",
    "discard": "Discard the already excluded record",
}


def touch(db, keys):
    db.executemany(
        "UPDATE orders SET generation = generation + 1 WHERE site = ? AND order_id = ?",
        sorted(set(keys)),
    )


def order_keys(links):
    return {(site, order) for site, order, _ in links}


def owner_for(rule):
    if rule == INPUT_VARIANCE:
        return "Materials"
    if rule == "POST_APPROVAL_CHANGE":
        return "Settlement"
    return "Production" if rule in PRODUCTION_RULES else "Integration"


def transition(db, case_id, state, actor, at, action, reason, observations, evidence=None):
    db.execute(
        """INSERT INTO transitions(case_id,state,actor,at,action,reason,observations,evidence)
           VALUES(?,?,?,?,?,?,?,?)""",
        (case_id, state, actor, at, action, reason, canonical(observations), evidence),
    )
    db.execute("UPDATE cases SET state = ? WHERE id = ?", (state, case_id))


def open_case(db, rule, identity, links, sources, revision, observations, now):
    identity = canonical([rule, *identity])
    existing = db.execute(
        "SELECT id FROM cases WHERE identity = ? AND state <> 'RESOLVED'", (identity,)
    ).fetchone()
    if existing:
        return existing["id"]
    case = db.execute(
        """INSERT INTO cases(identity,rule,owner,state,revision,observations)
           VALUES(?,?,?,'OPEN',?,?)""",
        (identity, rule, owner_for(rule), str(revision) if revision else None, canonical(observations)),
    ).lastrowid
    db.executemany("INSERT INTO case_orders VALUES(?,?,?,?)",
                   [(case, *link) for link in sorted(set(links))])
    db.executemany("INSERT INTO case_sources VALUES(?,?)",
                   [(case, seq) for seq in sorted(set(sources))])
    transition(db, case, "OPEN", "Synthetic gateway", now, "detect",
               observations["detail"], observations)
    return case


def quantity_observation(line, rule):
    material = rule == INPUT_VARIANCE
    plan = line["plan"]["input" if material else "good"]
    percent = 3 if material else 2
    return {
        "detail": f"Active {'material consumption' if material else 'good output'} is outside the policy limit.",
        "plan_grams": plan,
        "actual_grams": line["consumed" if material else "good"],
        "delta_grams": line["input_delta" if material else "good_delta"],
        "limit_percent": percent,
    }


def detect_quantities(db, key, revision, now):
    for plan in plans_at(db, key, revision):
        line = line_projection(db, plan)
        for rule in line["violations"]:
            source_ids = [plan["receipt"], line["close"]["seq"],
                          *(batch["receipt"] for batch in line["batches"])]
            open_case(db, rule, [*key, plan["line"], revision],
                      [(*key, plan["line"])], source_ids, revision,
                      quantity_observation(line, rule), now)


def get_case(db, case_id):
    case = db.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
    if not case:
        return None
    links = [dict(row) for row in db.execute(
        """SELECT link.site, link.order_id, link.line, o.generation FROM case_orders link
           JOIN orders o ON o.site = link.site AND o.order_id = link.order_id
           WHERE link.case_id = ? ORDER BY link.site, link.order_id, link.line""", (case_id,)
    )]
    sources = [dict(row) for row in db.execute(
        """SELECT r.seq, r.source, r.message_id, r.occurred_at, r.received_at,
                  r.outcome, r.site, r.order_id, r.line
           FROM case_sources cs JOIN receipts r ON r.seq = cs.receipt
           WHERE cs.case_id = ? ORDER BY r.seq""", (case_id,)
    )]
    history = [
        {**dict(row), "observations": json.loads(row["observations"])}
        for row in db.execute("SELECT * FROM transitions WHERE case_id = ? ORDER BY seq", (case_id,))
    ]
    generations = sorted({(link["site"], link["order_id"], link["generation"]) for link in links})
    return {
        **dict(case), "links": links, "sources": sources, "history": history,
        "observations": json.loads(case["observations"]),
        "token": canonical([history[-1]["seq"], generations]),
        "revision": int(case["revision"]) if case["revision"] else None,
    }


def cases_for(db, key):
    return [get_case(db, case_id) for case_id in case_ids_for(db, key)]


def resolution_options(rule):
    if rule in ACKNOWLEDGMENTS:
        return ["acknowledge"]
    if rule in QUANTITY_RULES:
        return ["correct"]
    if rule == "MESSAGE_ID_CONFLICT":
        return ["retain_original"]
    return ["discard", "correct"]
