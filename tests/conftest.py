import json
from pathlib import Path

import pytest

from reconciliation.adapters import Record, erp_records, mes_records
from reconciliation.cases import ROLES
from reconciliation.service import Reconciliation


FIXTURES = Path(__file__).resolve().parents[1] / "reconciliation" / "fixtures"
PERIOD = "2026-11"
DATE = "2026-11-18"


class Clock:
    def __init__(self):
        self.at = f"{DATE}T08:40:00Z"

    def __call__(self):
        return self.at


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(tmp_path, clock):
    return Reconciliation(tmp_path / "reconciliation.sqlite3", clock=clock)


def erp_template(order="A"):
    return list(erp_records(FIXTURES / order / "erp_order_lines.v1.csv"))[0].payload


def mes_templates(order="A"):
    return [record.payload for record in mes_records(FIXTURES / order / "mes_events.v1.jsonl")]


def intake(service, payload, source=None):
    raw = json.dumps(payload).encode() + b"\n"
    return service.ingest(Record(source or payload["source"], "synthetic-tests", 1, raw, payload))


def approve(service, order="A", *, key="approve-a", generation=None, reason="Evidence reconciles."):
    if generation is None:
        generation = service.order("S1", order)["generation"]
    return service.approve("S1", order, generation=generation, key=key, actor=ROLES["Settlement"], reason=reason)


def review(service, case, action, *, evidence=None, key=None, reason="Verified synthetic evidence."):
    return service.review(case["id"], token=case["token"], actor=ROLES[case["owner"]],
                          action=action, evidence=evidence, reason=reason,
                          key=key or f"case-{case['id']}-{action}")


def resolve(service, case, action, evidence=None):
    if case["state"] == "OPEN":
        review(service, case, "start")
    item = service.case(case["id"])
    return review(service, item, action, evidence=evidence or item["observations"].get("evidence_receipt"))


def current(service):
    return json.loads(service.export_current(PERIOD))["rows"]


def line(service, order="A"):
    return service.order("S1", order)["lines"][0]


def totals(item):
    return item["good"], item["scrap"], item["consumed"]


def correction(order="B", **changes):
    return mes_templates(order)[0] | {
        "message_id": f"{order}1-C2", "fact_revision": 2, "supersedes_message_id": f"{order}1",
        "correction_reason": "Corrected synthetic batch measurement.",
        "good": {"value": "993.000", "unit": "kg"}, "consumed": {"value": "1055.000", "unit": "kg"},
    } | changes
