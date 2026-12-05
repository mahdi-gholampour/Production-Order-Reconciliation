import json

import pytest

from reconciliation.cases import ROLES
from reconciliation.repository import ReconciliationError
from reconciliation.validation import InvalidSource, grams

from conftest import (
    DATE, FIXTURES, PERIOD, approve, correction, current, erp_template,
    intake, line, mes_templates, resolve, review, totals,
)


def test_a_mixed_units_fixed_contract(service):
    service.demo_seed()
    candidate = service.order("S1", "A")
    assert candidate["ready"]
    assert totals(candidate["lines"][0]) == (985000, 30000, 1040000)
    assert (line(service)["good_delta"], line(service)["input_delta"]) == (-15000, -10000)
    assert [r["received_at"] for r in candidate["receipts"]] == [
        f"{DATE}T08:00:00Z", f"{DATE}T08:11:00Z", f"{DATE}T08:21:00Z", f"{DATE}T08:31:00Z"
    ]
    assert current(service) == []
    result = approve(service)
    settlement = service.settlement("S1", "A", 1)
    expected = json.loads((FIXTURES / "A" / "expected-current.json").read_text())
    expected["rows"][0]["decision_id"] = settlement["decision_id"]
    expected["rows"][0]["settlement_id"] = settlement["settlement_id"]
    assert result["decision_id"] == settlement["decision_id"]
    assert result["settlement_id"] == settlement["settlement_id"]
    assert json.loads(service.export_current(PERIOD)) == expected
    assert service.export_current(PERIOD) == service.export_current(PERIOD)
    assert settlement["actor"] == ROLES["Settlement"]


def test_b_two_violations_and_no_override(service):
    service.demo_seed()
    assert totals(line(service, "B")) == (970000, 25000, 1085000)
    assert (line(service, "B")["good_delta"], line(service, "B")["input_delta"]) == (-30000, 35000)
    cases = service.order("S1", "B")["cases"]
    assert [(c["rule"], c["owner"]) for c in cases] == [
        ("GOOD_OUTPUT_SHORTFALL", "Production"), ("INPUT_CONSUMPTION_VARIANCE", "Materials")
    ]
    with pytest.raises(ReconciliationError, match="Approval blocked"):
        approve(service, "B")
    review(service, cases[0], "start")
    case = service.case(cases[0]["id"])
    generation = service.order("S1", "B")["generation"]
    with pytest.raises(ReconciliationError, match="still violates"):
        review(service, case, "correct", evidence=case["sources"][-1]["seq"])
    with pytest.raises(ReconciliationError, match="does not apply"):
        review(service, case, "discard", evidence=case["sources"][0]["seq"])
    assert service.order("S1", "B")["generation"] == generation
    assert len(service.case(case["id"])["history"]) == 2
    assert current(service) == []


@pytest.mark.parametrize(("changes", "code", "global_case"), [
    ({"good": {"value": "600", "unit": "lb"}}, "UNSUPPORTED_UNIT", False),
    ({"order_id": "MISSING"}, "UNKNOWN_ORDER", True),
    ({"site_id": "S2"}, "UNKNOWN_ORDER", True),
    ({"line_id": "900"}, "UNKNOWN_LINE", False),
    ({"order_revision": 31}, "UNKNOWN_ORDER_REVISION", False),
    ({"product_id": "WRONG"}, "PRODUCT_MISMATCH", False),
    ({"material_id": "WRONG"}, "MATERIAL_MISMATCH", False),
    ({"schema_version": 2}, "UNSUPPORTED_SCHEMA_VERSION", False),
    ({"schema_version": True}, "UNSUPPORTED_SCHEMA_VERSION", False),
    ({"order_revision": 1.0}, "INVALID_CONTRACT", False),
    ({"unexpected": 3}, "INVALID_CONTRACT", False),
    ({"occurred_at": "2026-02-29T08:10:00Z"}, "INVALID_TIMESTAMP", False),
    ({"occurred_at": "2026-11-18T08:10:00+00:00"}, "INVALID_TIMESTAMP", False),
    ({"product_id": "TIN-01\n"}, "INVALID_CONTRACT", False),
])
def test_c_quarantine_does_not_change_facts(service, changes, code, global_case):
    service.demo_seed()
    payload = mes_templates()[0] | {"message_id": "C-A1", "batch_id": "C-BATCH"} | changes
    generation = service.order("S1", "A")["generation"]
    item = intake(service, payload)
    assert item["outcome"] == "quarantined"
    assert item["rule"] == code
    assert totals(line(service)) == (985000, 30000, 1040000)
    case = service.queue()[0]
    assert case["rule"] == code
    assert bool(case["links"]) != global_case
    assert (service.order("S1", "A")["generation"] == generation) == global_case
    assert intake(service, payload)["outcome"] == "replay"
    assert service.queue()[0]["id"] == case["id"]


def test_c_malformed_adapters_and_replacement(service, tmp_path):
    service.demo_seed()
    bad_erp = tmp_path / "bad-row.csv"
    header = (FIXTURES / "A" / "erp_order_lines.v1.csv").read_bytes().splitlines()[0]
    bad_erp.write_bytes(header + b"\n1,ERP,BROKEN,S1,A,10,1\n")
    bad_mes = tmp_path / "bad-message.jsonl"
    bad_mes.write_bytes(b'{"message_id":"BROKEN-MES","site_id":"S1","order_id":"A","line_id":"10","good":\n{bad\n')
    assert service.import_file("ERP", bad_erp)[0]["rule"] == "MALFORMED_RECORD"
    assert [r["rule"] for r in service.import_file("MES", bad_mes)] == ["MALFORMED_RECORD"] * 2
    assert len(service.order("S1", "A")["blockers"]) == 2
    assert service.queue()[0]["links"] == []
    assert service.queue()[1]["sources"][0]["message_id"] == "BROKEN-MES"
    assert all(r["outcome"] == "replay" for r in service.import_file("MES", bad_mes))
    bad = correction(good={"value": "2", "unit": "lb"})
    assert intake(service, bad)["rule"] == "UNSUPPORTED_UNIT"
    assert totals(line(service, "B")) == (970000, 25000, 1085000)
    case = service.queue()[0]
    review(service, case, "start")
    state = service.case(case["id"])
    with pytest.raises(ReconciliationError, match="later, validated replacement"):
        review(service, state, "correct", evidence=state["sources"][0]["seq"])
    fixed = intake(service, correction(message_id="B1-VALID"))
    assert resolve(service, state, "correct", fixed["receipt"])["state"] == "RESOLVED"
    assert totals(line(service, "B")) == (993000, 25000, 1055000)


def test_d_replay_conflict_cross_order_and_restore(service):
    service.demo_seed()
    approve(service)
    historical = service.export_settlement("S1", "A", 1)
    original = mes_templates()[0]
    generation = service.order("S1", "A")["generation"]
    assert intake(service, original)["outcome"] == "replay"
    assert intake(service, dict(reversed(list(original.items()))))["outcome"] == "replay"
    state = service.order("S1", "A")
    assert state["generation"] == generation and state["blockers"] == []
    assert [r["outcome"] for r in state["receipts"] if r["message_id"] == "A1"] == [
        "applied", "replay", "replay"
    ]
    assert current(service)[0]["settlement_version"] == 1

    collision = original | {"good": {"value": "0.601125", "unit": "tonne"}}
    conflict = intake(service, collision)
    assert conflict["outcome"] == "conflict"
    case = service.queue()[0]
    assert case["rule"] == "MESSAGE_ID_CONFLICT"
    assert {source["outcome"] for source in case["sources"]} == {"applied", "conflict"}
    assert intake(service, collision)["outcome"] == "replay"
    assert service.queue()[0]["id"] == case["id"]
    assert totals(line(service)) == (985000, 30000, 1040000)
    assert current(service) == []
    assert service.export_settlement("S1", "A", 1) == historical

    cross = intake(service, collision | {"order_id": "B"})
    assert cross["outcome"] == "conflict"
    cross_case = service.queue()[0]
    assert [link["order_id"] for link in cross_case["links"]] == ["A", "B"]
    assert case["id"] in service.order("S1", "A")["blockers"]
    resolve(service, service.case(case["id"]), "retain_original")
    assert current(service) == []
    resolve(service, service.case(cross_case["id"]), "retain_original")
    assert current(service)[0]["settlement_version"] == 1
    assert len(service.order("S1", "A")["settlements"]) == 1


def test_e_late_event_after_approval(service, clock):
    service.demo_seed()
    v1 = approve(service)
    before = service.export_settlement("S1", "A", 1)
    clock.at = f"{DATE}T08:50:00Z"
    payload = mes_templates()[0] | {
        "message_id": "A3", "batch_id": "BATCH-A3", "occurred_at": f"{DATE}T08:25:00Z",
        "good": {"value": "10.000", "unit": "kg"}, "scrap": {"value": "3.000", "unit": "kg"},
        "consumed": {"value": "12.000", "unit": "kg"},
    }
    late = intake(service, payload)
    assert totals(line(service)) == (995000, 33000, 1052000)
    assert service.source(late["receipt"])["received_at"] == f"{DATE}T08:50:00Z"
    assert current(service) == []
    assert service.export_settlement("S1", "A", 1) == before
    for rule in ("LATE_BATCH", "POST_APPROVAL_CHANGE"):
        item = next(case for case in service.order("S1", "A")["cases"] if case["rule"] == rule)
        resolve(service, item, "acknowledge")
    assert current(service) == []
    v2 = approve(service, key="approve-late")
    assert v2["version"] == 2 and v2["settlement_id"] != v1["settlement_id"]
    assert [(row["settlement_version"], row["good_kg"], row["scrap_kg"], row["consumed_kg"])
            for row in current(service)] == [(2, "995.000", "33.000", "1052.000")]
    assert service.export_settlement("S1", "A", 1) == before


def test_e_later_business_time_is_ineligible_before_close_receipt(service, clock):
    a1, a2, close = mes_templates()
    intake(service, erp_template())
    intake(service, a1)
    clock.at = f"{DATE}T08:31:00Z"
    after = intake(service, a2 | {"occurred_at": f"{DATE}T08:31:00Z"})
    clock.at = f"{DATE}T08:32:00Z"
    intake(service, close)
    state = service.order("S1", "A")
    assert totals(state["lines"][0]) == (600125, 10250, 630500)
    assert [batch["message_id"] for batch in state["lines"][0]["excluded"]] == ["A2"]
    assert service.source(after["receipt"])["outcome"] == "ineligible"
    assert {case["rule"] for case in state["cases"]} == {
        "BATCH_AFTER_CLOSE", "GOOD_OUTPUT_SHORTFALL", "INPUT_CONSUMPTION_VARIANCE"
    }
    after_again = intake(service, a2 | {"message_id": "A4", "batch_id": "BATCH-A4",
                                      "occurred_at": f"{DATE}T08:31:00Z"})
    assert after_again["outcome"] == "quarantined" and after_again["rule"] == "BATCH_AFTER_CLOSE"


def test_f_correct_review_approve_and_recurrence(service):
    service.demo_seed()
    changed = intake(service, correction())
    assert changed["outcome"] == "applied"
    assert totals(line(service, "B")) == (993000, 25000, 1055000)
    assert (line(service, "B")["good_delta"], line(service, "B")["input_delta"]) == (-7000, 5000)
    assert current(service) == []
    initial = service.order("S1", "B")["cases"]
    for case in initial:
        fresh = service.case(case["id"])
        resolve(service, fresh, "correct", changed["receipt"])
    assert current(service) == []
    approve(service, "B", key="approve-b")
    assert [(r["order_id"], r["settlement_version"], r["mes_batch_message_ids"])
            for r in current(service)] == [("B", 1, ["B1-C2"])]
    state = service.order("S1", "B")
    assert any(r["message_id"] == "B1" for r in state["receipts"])
    assert [entry["state"] for entry in state["cases"][0]["history"]] == [
        "OPEN", "IN_REVIEW", "RESOLVED"
    ]
    assert state["cases"][0]["history"][-1]["evidence"] == changed["receipt"]

    recurrence = mes_templates("B")[0] | {
        "message_id": "B1-C3", "fact_revision": 3, "supersedes_message_id": "B1-C2",
        "correction_reason": "New synthetic measurement.",
    }
    intake(service, recurrence)
    active = service.order("S1", "B")
    assert {case["rule"] for case in active["cases"] if case["state"] == "OPEN"} == {
        "POST_APPROVAL_CHANGE", "GOOD_OUTPUT_SHORTFALL", "INPUT_CONSUMPTION_VARIANCE"
    }
    assert len(active["cases"]) == 5
    assert current(service) == []


@pytest.mark.parametrize(("changes", "rule"), [
    ({"fact_revision": 3}, "INVALID_FACT_REVISION"),
    ({"supersedes_message_id": "WRONG"}, "INVALID_FACT_PREDECESSOR"),
    ({"occurred_at": f"{DATE}T08:09:00Z"}, "INVALID_FACT_PREDECESSOR"),
    ({"batch_id": "WRONG"}, "INVALID_FACT_REVISION"),
    ({"correction_reason": " "}, "INVALID_FACT_REVISION"),
    ({"fact_revision": 1, "supersedes_message_id": None}, "INVALID_FACT_REVISION"),
    ({"material_id": "WRONG"}, "MATERIAL_MISMATCH"),
])
def test_f_bad_correction_preserves_predecessor(service, changes, rule):
    service.demo_seed()
    assert intake(service, correction(**changes))["rule"] == rule
    assert [batch["message_id"] for batch in line(service, "B")["batches"]] == ["B1"]


def submit_plan(service, revision, line_id):
    return intake(service, erp_template() | {
        "order_id": "G", "line_id": line_id, "line_count": 2, "order_revision": revision,
        "message_id": f"ERP-G-{revision}-{line_id}",
        "planned_good_value": "1" if revision == 1 else "0.990",
    })


def submit_line(service, revision, line_id):
    source = mes_templates()
    return [intake(service, record | {
        "order_id": "G", "line_id": line_id, "order_revision": revision,
        "message_id": f"G-{revision}-{line_id}-{record['message_id']}",
    }) for record in source]


def test_g_entire_order_and_fresh_revision_evidence(service):
    assert submit_plan(service, 1, "10")["outcome"] == "pending"
    assert submit_plan(service, 1, "20")["outcome"] == "applied"
    submit_line(service, 1, "10")
    with pytest.raises(ReconciliationError, match="Line 20 needs"):
        approve(service, "G")
    assert current(service) == []
    submit_line(service, 1, "20")
    approve(service, "G", key="approve-g")
    assert [(r["line_id"], r["settlement_version"]) for r in current(service)] == [("10", 1), ("20", 1)]
    history = service.export_settlement("S1", "G", 1)
    assert submit_plan(service, 2, "20")["outcome"] == "pending"
    pending = service.order("S1", "G")
    assert pending["revision"] == 1 and pending["pending"] == [2]
    assert current(service) == []
    with pytest.raises(ReconciliationError, match="pending ERP revision"):
        approve(service, "G", key="approve-pending")
    assert submit_plan(service, 2, "10")["outcome"] == "applied"
    changed = service.order("S1", "G")
    assert changed["revision"] == 2
    assert all(totals(item) == (None, None, None) for item in changed["lines"])
    assert service.export_settlement("S1", "G", 1) == history
    submit_line(service, 2, "20")
    assert current(service) == []
    submit_line(service, 2, "10")
    for item in service.order("S1", "G")["cases"]:
        resolve(service, service.case(item["id"]), "acknowledge")
    approve(service, "G", key="approve-g2")
    assert [(r["line_id"], r["order_revision"], r["settlement_version"]) for r in current(service)] == [
        ("10", 2, 2), ("20", 2, 2)
    ]
    assert service.export_settlement("S1", "G", 1) == history


def test_g_out_of_order_rosters_and_inconsistent_rows(service):
    assert submit_plan(service, 3, "10")["outcome"] == "pending"
    assert submit_plan(service, 3, "20")["outcome"] == "pending"
    assert service.order("S1", "G")["revision"] == 0
    assert submit_plan(service, 1, "10")["outcome"] == "pending"
    bad = erp_template() | {"order_id": "G", "line_id": "20", "message_id": "ERP-G-BAD-20",
                            "line_count": 2, "period": "2026-12"}
    assert intake(service, bad)["rule"] == "ERP_REVISION_INCONSISTENT"
    submit_plan(service, 1, "20")
    assert service.order("S1", "G")["revision"] == 1
    assert service.order("S1", "G")["pending"] == [3]
    assert intake(service, bad | {"message_id": "ERP-G-R2-BAD", "order_revision": 2})["rule"] == "ERP_ROSTER_MISMATCH"
    submit_plan(service, 2, "10")
    submit_plan(service, 2, "20")
    assert service.order("S1", "G")["revision"] == 3


@pytest.mark.parametrize(("good", "consumed", "codes"), [
    ("980.000", "1018.500", set()),
    ("1020.000", "1081.500", set()),
    ("979.999", "1018.499", {"GOOD_OUTPUT_SHORTFALL", "INPUT_CONSUMPTION_VARIANCE"}),
    ("1020.001", "1081.501", {"GOOD_OUTPUT_EXCESS", "INPUT_CONSUMPTION_VARIANCE"}),
])
def test_h_inclusive_gram_boundaries_and_literal_zero_scrap(service, good, consumed, codes):
    a1, _, close = mes_templates()
    intake(service, erp_template())
    intake(service, a1 | {"good": {"value": good, "unit": "kg"},
                          "consumed": {"value": consumed, "unit": "kg"},
                          "scrap": {"value": "0", "unit": "kg"}})
    intake(service, close)
    assert line(service)["scrap"] == 0
    assert {case["rule"] for case in service.queue()} == codes
    if not codes:
        approve(service)
        assert current(service)[0]["scrap_kg"] == "0.000"


@pytest.mark.parametrize(("value", "unit", "result"), [
    ("0.001", "kg", 1), ("0.000001", "tonne", 1), ("1000000.000000", "tonne", 10**12),
    ("1000000000.000", "kg", 10**12), ("0.0000", "kg", "INVALID_QUANTITY"),
    ("0.0000001", "tonne", "INVALID_QUANTITY"), ("1000000000.001", "kg", "INVALID_QUANTITY"),
    ("1", "lb", "UNSUPPORTED_UNIT"), ("1e3", "kg", "INVALID_QUANTITY"),
    ("+1", "kg", "INVALID_QUANTITY"), ("-0", "kg", "INVALID_QUANTITY"),
])
def test_h_decimal_contract(value, unit, result):
    if isinstance(result, int):
        assert grams(value, unit) == result
    else:
        with pytest.raises(InvalidSource) as error:
            grams(value, unit)
        assert error.value.rule == result
