import csv
import re
from html import unescape

import pytest

from reconciliation.adapters import ERP_HEADER
from reconciliation.cases import ROLES
from reconciliation.repository import ReconciliationError
from reconciliation.web import create_app

from conftest import PERIOD, approve, erp_template, intake, mes_templates, review


def import_rows(service, tmp_path, name, rows):
    path = tmp_path / f"{name}.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=ERP_HEADER)
        writer.writeheader()
        writer.writerows(rows)
    return service.import_file("ERP", path)


def plan(line, revision, *, order="X", **changes):
    return erp_template() | {
        "order_id": order, "line_id": line, "order_revision": revision,
        "message_id": f"ERP-{order}-{revision}-{line}", "line_count": 2,
        "planned_good_value": "1000", "planned_good_unit": "kg",
        "planned_input_value": "1050", "planned_input_unit": "kg",
    } | changes


def roster_case(service, bad):
    item = next(case for case in service.order("S1", "X")["cases"]
                if case["observations"].get("evidence_receipt") == bad)
    assert item["rule"] == "ERP_ROSTER_MISMATCH"
    return item


def snapshot(service, case_id):
    order = service.order("S1", "X")
    historical = [service.export_settlement("S1", "X", settlement["version"]) for
                  settlement in order["settlements"]]
    return service.case(case_id), order, service.export_current(PERIOD), historical


def command(client, item, action, evidence=None):
    path = f"/cases/{item['id']}"
    page = client.get(path)
    assert page.status_code == 200
    fields = {
        name: unescape(re.search(fr'name="{name}" value="([^"]+)"', page.get_data(as_text=True))[1])
        for name in ("csrf", "token", "key")
    }
    fields.update(actor=ROLES[item["owner"]], action=action, reason="Checked against the ERP roster.")
    if evidence is not None:
        fields["evidence"] = evidence
    return client.post(f"{path}/review", data=fields)


def test_wrong_product_on_known_line_rejects_other_line_via_web(service, tmp_path):
    base_10, base_20, rejected, other, correct = import_rows(service, tmp_path, "reported", [
        plan("10", 1), plan("20", 1),
        plan("10", 2, message_id="X-BAD-PRODUCT-10", product_id="WRONG-PRODUCT"),
        plan("20", 2), plan("10", 2),
    ])
    assert [row["outcome"] for row in (base_10, base_20, rejected, other, correct)] == [
        "pending", "applied", "quarantined", "pending", "applied",
    ]
    assert service.source(other["receipt"])["outcome"] == "applied"
    item = roster_case(service, rejected["receipt"])
    with create_app(service).test_client() as client:
        assert command(client, item, "start").status_code == 303
        before = snapshot(service, item["id"])
        response = command(client, item, "correct", other["receipt"])
        assert response.status_code == 409
        assert b"line_id" in response.data
        assert snapshot(service, item["id"]) == before
        assert command(client, item, "correct", correct["receipt"]).status_code == 303
    item = service.case(item["id"])
    assert item["state"] == "RESOLVED"
    assert [entry["evidence"] for entry in item["history"]] == [None, None, correct["receipt"]]
    assert service.source(correct["receipt"])["message_id"] == "ERP-X-2-10"


@pytest.mark.parametrize(("phase", "bad_line", "bad_fields"), [
    pytest.param("immediate", "10", {"material_id": "WRONG-MATERIAL"}, id="known-material"),
    pytest.param("immediate", "10", {"period": "2026-12"}, id="known-period"),
    pytest.param("immediate", "10", {"line_count": 1}, id="known-line-count"),
    pytest.param("immediate", "99", {}, id="unknown-line"),
    pytest.param("staged", "10", {"product_id": "WRONG-PRODUCT"}, id="staged-known-product"),
    pytest.param("staged", "99", {}, id="staged-unknown-line"),
    pytest.param("staged-full", "10", {}, id="staged-roster-size"),
])
def test_erp_roster_correction_identity_matrix(service, tmp_path, phase, bad_line, bad_fields):
    baseline = [plan("10", 1), plan("20", 1)]
    bad = plan(bad_line, 2, message_id="X-BAD", **bad_fields)
    other = None
    if phase == "immediate":
        import_rows(service, tmp_path, "baseline", baseline)
        for line in ("10", "20"):
            for mes in mes_templates():
                intake(service, mes | {"order_id": "X", "line_id": line,
                                       "message_id": f"{line}-{mes['message_id']}"})
        approve(service, "X")
        assert service.order("S1", "X")["settlements"]
        rejected, = import_rows(service, tmp_path, "rejected", [bad])
        assert rejected["outcome"] == "quarantined"
    else:
        if phase == "staged-full":
            other, extra, rejected = import_rows(service, tmp_path, "staged", [
                plan("20", 2), plan("99", 2), bad,
            ])
            assert (other["outcome"], extra["outcome"], rejected["outcome"]) == (
                "pending", "pending", "quarantined",
            )
        else:
            rejected, = import_rows(service, tmp_path, "staged", [bad])
            assert rejected["outcome"] == "pending"
        import_rows(service, tmp_path, "baseline", baseline)
        assert service.source(rejected["receipt"])["outcome"] == "quarantined"

    if other is None:
        other, = import_rows(service, tmp_path, "other-line", [plan("20", 2)])
    correct, _, _, wrong_order, _, wrong_revision, _ = import_rows(service, tmp_path, "evidence", [
        plan("10", 2),
        plan("10", 1, order="Y"), plan("20", 1, order="Y"),
        plan("10", 2, order="Y"), plan("20", 2, order="Y"),
        plan("10", 3), plan("20", 3),
    ])
    for evidence in (other, correct, wrong_order, wrong_revision):
        assert service.source(evidence["receipt"])["outcome"] == "applied"

    item = roster_case(service, rejected["receipt"])
    review(service, item, "start")
    item = service.case(item["id"])
    before = snapshot(service, item["id"])
    assert before[0]["state"] == "IN_REVIEW"
    invalid = [(wrong_order, "order_id"), (wrong_revision, "order_revision")]
    if bad_line == "10":
        expected = "later, validated" if phase == "staged-full" else "line_id"
        invalid.insert(0, (other, expected))
    for evidence, field in invalid:
        with pytest.raises(ReconciliationError, match=field):
            review(service, item, "correct", evidence=evidence["receipt"])
        assert snapshot(service, item["id"]) == before

    review(service, item, "correct", evidence=correct["receipt"])
    after = service.case(item["id"])
    assert after["state"] == "RESOLVED"
    assert [entry["evidence"] for entry in after["history"]] == [None, None, correct["receipt"]]


def test_staged_rejection_without_authoritative_identity_requires_discard(service, tmp_path):
    pending, rejected, _, _, other, _ = import_rows(service, tmp_path, "unestablished", [
        plan("20", 2, line_count=1), plan("10", 2, line_count=1),
        plan("10", 1, order="Y"), plan("20", 1, order="Y"),
        plan("10", 2, order="Y"), plan("20", 2, order="Y"),
    ])
    assert pending["outcome"] == "pending" and rejected["outcome"] == "quarantined"
    assert service.source(other["receipt"])["outcome"] == "applied"
    item = roster_case(service, rejected["receipt"])
    review(service, item, "start")
    item = service.case(item["id"])
    before = snapshot(service, item["id"])
    with pytest.raises(ReconciliationError, match="authoritative ERP roster has not been established"):
        review(service, item, "correct", evidence=other["receipt"])
    assert snapshot(service, item["id"]) == before

    review(service, item, "discard", evidence=rejected["receipt"])
    assert service.case(item["id"])["state"] == "RESOLVED"
