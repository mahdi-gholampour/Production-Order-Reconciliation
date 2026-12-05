import json
import re
import sqlite3

import pytest

from reconciliation.repository import ReconciliationError
from reconciliation.web import create_app

from conftest import approve, current, erp_template, intake, line, mes_templates, review, totals
from test_cli import invoke


def linked_case(service, receipt):
    return next(case for case in service.queue()
                if case["observations"].get("evidence_receipt") == receipt)


def test_x1_invalid_utf8_holds_approved_order_and_preserves_receipt(service, tmp_path):
    service.demo_seed()
    approve(service)
    history = service.export_settlement("S1", "A", 1)
    raw = (b'{"site_id":"S1","order_id":"A","line_id":"10","message_id":"INVALID-ENC",'
           b'"good":{"value":"1\xff","unit":"kg"}}\n')
    path = tmp_path / "bad.jsonl"
    path.write_bytes(raw)

    result, = service.import_file("MES", path)
    assert (result["outcome"], result["rule"]) == ("quarantined", "MALFORMED_RECORD")
    receipt = result["receipt"]
    with sqlite3.connect(service.repository.path) as db:
        assert db.execute("SELECT raw, canonical FROM receipts WHERE seq = ?", (receipt,)).fetchone() == (raw, None)
    case = linked_case(service, receipt)
    assert [(link["site"], link["order_id"], link["line"]) for link in case["links"]] == [("S1", "A", "10")]
    assert service.source(receipt)["message_id"] == "INVALID-ENC"
    assert totals(line(service)) == (985000, 30000, 1040000)
    assert current(service) == []
    assert service.export_settlement("S1", "A", 1) == history
    generation = service.order("S1", "A")["generation"]
    replay, = service.import_file("MES", path)
    assert replay["outcome"] == "replay" and replay["replay_of"] == receipt
    assert service.order("S1", "A")["blockers"] == [case["id"]]
    assert service.order("S1", "A")["generation"] == generation


@pytest.mark.parametrize(("fields", "tail", "links"), [
    (b'"site_id":"S1","order_id":"A","line_id":"\xff"', b'', [("S1", "A", "")]),
    (b'"site_id":"S1","order_id":"A","line_id":"10","line_id":"20"', b'', [("S1", "A", "")]),
    (b'"site_id":"S1","order_id":"A","line_id":"10"', b',"order_id":"B"', []),
    (b'"site_id":"S1","order_id":"ABSENT","line_id":"10"', b'', []),
    (b'"wrapper":{"site_id":"S1","order_id":"A","line_id":"10"}', b'', []),
    (b'"site_id":"S1","order_id":"A\xff","line_id":"10"', b'', []),
])
def test_x1_malformed_mes_only_links_unambiguous_top_level_keys(service, tmp_path, fields, tail, links):
    service.demo_seed()
    approve(service)
    path = tmp_path / "unassignable.jsonl"
    path.write_bytes(b'{' + fields + b',"value":"\xff"' + tail + b'}\n')
    result, = service.import_file("MES", path)
    assert result["rule"] == "MALFORMED_RECORD"
    case = linked_case(service, result["receipt"])
    assert [(link["site"], link["order_id"], link["line"]) for link in case["links"]] == links
    assert len(current(service)) == (0 if links else 1)


def test_x1_unfinished_duplicate_key_does_not_link_the_first_value(service, tmp_path):
    service.demo_seed()
    path = tmp_path / "duplicate.jsonl"
    path.write_bytes(b'{"site_id":"S1","order_id":"A","order_id":\n')
    result, = service.import_file("MES", path)
    assert linked_case(service, result["receipt"])["links"] == []


@pytest.mark.parametrize(("extra_identity", "wrong_fields", "mismatch"), [
    (b'', {"line_id": "20"}, "line_id"),
    (b'', {"batch_id": "UNRELATED"}, "batch_id"),
    (b'', {"order_revision": 2}, "order_revision"),
    (b',"order_revision":1,"event_type":"batch_actual","fact_revision":1',
     {"order_revision": 2}, "order_revision"),
])
def test_x2_malformed_batch_rejects_unrelated_evidence_then_accepts_matching_evidence(
        service, tmp_path, extra_identity, wrong_fields, mismatch):
    for line_id in ("10", "20"):
        intake(service, erp_template() | {"order_id": "X", "message_id": f"X-{line_id}-1",
                                         "line_id": line_id, "line_count": 2})
    path = tmp_path / "bad-batch.jsonl"
    path.write_bytes(b'{"message_id":"BAD-10","site_id":"S1","order_id":"X","line_id":"10",'
                     b'"batch_id":"MISSING-10"' + extra_identity + b',"good":\n')
    record, = service.import_file("MES", path)
    if wrong_fields.get("order_revision") == 2:
        intake(service, erp_template() | {"order_id": "X", "message_id": "X-10-2",
                                         "line_count": 2, "order_revision": 2})
    base = mes_templates()[0] | {"order_id": "X", "batch_id": "MISSING-10"}
    wrong = intake(service, base | wrong_fields | {"message_id": "UNRELATED"})
    case = linked_case(service, record["receipt"])
    review(service, case, "start")
    started = service.case(case["id"])
    before = service.order("S1", "X")
    with pytest.raises(ReconciliationError, match=mismatch):
        review(service, started, "correct", evidence=wrong["receipt"])
    after = service.order("S1", "X")
    for field in ("generation", "lines", "blockers", "settlements"):
        assert after[field] == before[field]
    assert service.case(case["id"])["history"] == started["history"]
    assert current(service) == []

    matching = intake(service, base | {"message_id": "VALID-10"})
    assert matching["outcome"] == "applied"
    started = service.case(case["id"])
    assert review(service, started, "correct", evidence=matching["receipt"])["state"] == "RESOLVED"
    assert service.case(case["id"])["history"][-1]["evidence"] == matching["receipt"]


def test_x2_insufficient_identity_cannot_claim_correction(service, tmp_path):
    service.demo_seed()
    path = tmp_path / "insufficient.jsonl"
    path.write_bytes(b'{"site_id":"S1","order_id":"A","line_id":"10","message_id":"INSUFFICIENT","good":\n')
    bad, = service.import_file("MES", path)
    later = intake(service, mes_templates()[0] | {"batch_id": "NEW", "message_id": "LATER"})
    case = linked_case(service, bad["receipt"])
    review(service, case, "start")
    case = service.case(case["id"])
    with pytest.raises(ReconciliationError, match="identity"):
        review(service, case, "correct", evidence=later["receipt"])
    assert service.case(case["id"])["history"] == case["history"]
    assert review(service, case, "discard", evidence=bad["receipt"])["state"] == "RESOLVED"


@pytest.mark.parametrize("invalid_header", [False, True])
def test_x3_cli_quarantines_oversized_csv_and_processes_next_row(service, tmp_path, invalid_header):
    service.demo_seed()
    columns = list(erp_template())
    header = ",".join(columns) + (",unexpected" if invalid_header else "") + "\n"

    def row(order_id, quantity):
        plan = erp_template() | {"order_id": order_id, "message_id": f"CSV-{order_id}",
                                 "planned_good_value": quantity}
        return ",".join(str(plan[field]) for field in columns) + (",extra" if invalid_header else "") + "\n"

    bad = row("A", "9" * 131_073).encode()
    file_path = tmp_path / "oversized.csv"
    file_path.write_bytes(header.encode() + bad + row("NEXT", "1").encode())
    result = invoke(service.repository.path, "ingest-erp", file_path, check=False)
    assert result.returncode == 0, result.stderr
    rows = json.loads(result.stdout)
    assert [row["outcome"] for row in rows] == (
        ["quarantined"] * 3 if invalid_header else ["quarantined", "applied"]
    )
    receipt = rows[-2]["receipt"]
    with sqlite3.connect(service.repository.path) as db:
        assert db.execute("SELECT raw,canonical FROM receipts WHERE seq = ?", (receipt,)).fetchone() == (bad, None)
    case = linked_case(service, receipt)
    assert case["rule"] == "MALFORMED_RECORD"
    assert [(link["order_id"], link["line"]) for link in case["links"]] == [("A", "10")]
    assert service.source(rows[-1]["receipt"])["message_id"] == "CSV-NEXT"
    assert bool(service.order("S1", "NEXT")) is not invalid_header


def test_x4_receipt_back_link_uses_existing_order_or_queue(service):
    service.demo_seed()
    orphan = intake(service, mes_templates()[0] | {"order_id": "ABSENT", "message_id": "ORPHAN"})
    assert orphan["rule"] == "UNKNOWN_ORDER"
    client = create_app(service).test_client()
    for path, target in (("/sources/MES/ORPHAN", "/"), ("/sources/MES/A1", "/orders/S1/A")):
        response = client.get(path, follow_redirects=True)
        assert response.status_code == 200
        link = re.search(rb'class="back" href="([^"]+)"', response.data)
        assert link
        href = link[1].decode()
        assert client.get(href).status_code == 200
        assert href == target


@pytest.mark.parametrize("ambiguous_fields", [
    b',"order_revision":1,"order_revision":2,"batch_id":"NEW"',
    b',"batch_id":"NEW","batch_id":"OTHER"',
])
def test_x2_ambiguous_revision_or_batch_does_not_authorize_correction(service, tmp_path, ambiguous_fields):
    service.demo_seed()
    path = tmp_path / "ambiguous-batch.jsonl"
    path.write_bytes(b'{"site_id":"S1","order_id":"A","line_id":"10","message_id":"AMBIGUOUS"'
                     + ambiguous_fields + b',"good":\n')
    bad, = service.import_file("MES", path)
    matching_prefix = intake(service, mes_templates()[0] | {"batch_id": "NEW", "message_id": "LATER"})
    case = linked_case(service, bad["receipt"])
    review(service, case, "start")
    started = service.case(case["id"])
    with pytest.raises(ReconciliationError, match="identity"):
        review(service, started, "correct", evidence=matching_prefix["receipt"])
    assert service.case(case["id"])["history"] == started["history"]


def test_x2_completion_needs_a_matching_event_type(service, tmp_path):
    intake(service, erp_template())
    path = tmp_path / "bad-close.jsonl"
    path.write_bytes(b'{"site_id":"S1","order_id":"A","line_id":"10","message_id":"BAD-CLOSE",'
                     b'"order_revision":1,"event_type":"line_complete","occurred_at":\n')
    bad, = service.import_file("MES", path)
    batch = intake(service, mes_templates()[0])
    close = intake(service, mes_templates()[-1])
    case = linked_case(service, bad["receipt"])
    review(service, case, "start")
    started = service.case(case["id"])
    with pytest.raises(ReconciliationError, match="event_type"):
        review(service, started, "correct", evidence=batch["receipt"])
    assert review(service, started, "correct", evidence=close["receipt"])["state"] == "RESOLVED"


@pytest.mark.parametrize("rule", ["UNKNOWN_LINE", "ERP_ROSTER_MISMATCH"])
def test_x2_allows_a_validated_replacement_for_a_known_bad_line_reference(service, rule):
    intake(service, erp_template())
    if rule == "UNKNOWN_LINE":
        original = mes_templates()[0]
    else:
        original = erp_template() | {"order_revision": 2, "message_id": "NEW-PLAN"}
    bad = intake(service, original | {"message_id": "BAD-LINE", "line_id": "99"})
    assert bad["rule"] == rule
    replacement = intake(service, original)
    assert replacement["outcome"] == "applied"
    case = linked_case(service, bad["receipt"])
    review(service, case, "start")
    started = service.case(case["id"])
    assert review(service, started, "correct", evidence=replacement["receipt"])["state"] == "RESOLVED"
