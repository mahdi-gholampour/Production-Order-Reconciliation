import json
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from reconciliation.cases import ROLES
from reconciliation.repository import BusyWrite, ReconciliationError
from reconciliation.service import Reconciliation, write_export

from conftest import (
    PERIOD, approve, correction, current, erp_template, intake, line, mes_templates, review, totals,
)


def simultaneous(*calls):
    barrier = threading.Barrier(len(calls), timeout=5)

    def invoke(call):
        barrier.wait()
        try:
            return call()
        except ReconciliationError as error:
            return error

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(invoke, calls))


def test_i_independent_connections_message_and_fact_contention(service, clock):
    peer = Reconciliation(service.repository.path, clock=clock)
    intake(service, erp_template())
    a1 = mes_templates()[0]
    same = simultaneous(lambda: intake(service, a1), lambda: intake(peer, a1))
    assert {item["outcome"] for item in same} == {"applied", "replay"}
    assert totals(line(service)) == (600125, 10250, 630500)
    first = correction("A")
    second = first | {"message_id": "A1-RIVAL", "good": {"value": "613.000", "unit": "kg"}}
    rival = simultaneous(lambda: intake(service, first), lambda: intake(peer, second))
    assert {item["outcome"] for item in rival} == {"applied", "quarantined"}
    assert next(item["rule"] for item in rival if item["outcome"] == "quarantined") == "FACT_REVISION_CONFLICT"
    active = line(service)["batches"]
    assert len(active) == 1 and active[0]["fact_revision"] == 2
    assert active[0]["receipt"] == next(item["receipt"] for item in rival if item["outcome"] == "applied")


def test_i_review_and_approval_idempotency_under_contention(service, clock):
    service.demo_seed()
    peer = Reconciliation(service.repository.path, clock=clock)
    item = service.order("S1", "B")["cases"][0]
    paired_review = simultaneous(lambda: review(service, item, "start"),
                                 lambda: review(peer, item, "start"))
    assert paired_review[0] == paired_review[1]
    assert len(service.case(item["id"])["history"]) == 2
    with pytest.raises(ReconciliationError, match="different command"):
        review(peer, item, "start", reason="Changed rationale.")
    with pytest.raises(ReconciliationError, match="Stale review"):
        review(peer, item, "start", key="new-review")

    generation = service.order("S1", "A")["generation"]
    paired_approval = simultaneous(
        lambda: approve(service, generation=generation, key="contender-one"),
        lambda: approve(peer, generation=generation, key="contender-two"),
    )
    winners = [index for index, result in enumerate(paired_approval) if isinstance(result, dict)]
    assert len(winners) == 1
    winner = winners[0]
    assert "Stale candidate" in str(paired_approval[1 - winner])
    key = ["contender-one", "contender-two"][winner]
    assert approve(peer, generation=generation, key=key) == paired_approval[winner]
    with pytest.raises(ReconciliationError, match="different command"):
        approve(peer, generation=generation, key=key, reason="Changed rationale.")
    with pytest.raises(ReconciliationError, match="already has"):
        approve(peer, key="try-again-clean")
    order = service.order("S1", "A")
    assert len(order["settlements"]) == 1
    assert len(current(service)) == 1


def test_i_identical_approval_command_returns_committed_result(service, clock):
    service.demo_seed()
    peer = Reconciliation(service.repository.path, clock=clock)
    generation = service.order("S1", "A")["generation"]
    results = simultaneous(lambda: approve(service, generation=generation),
                           lambda: approve(peer, generation=generation))
    assert isinstance(results[0], dict) and results[0] == results[1]
    assert len(service.order("S1", "A")["settlements"]) == 1


def test_i_stale_generation_after_ingest_and_failed_approval_are_atomic(service):
    service.demo_seed()
    old = service.order("S1", "A")["generation"]
    intake(service, mes_templates()[0] | {"message_id": "BAD", "material_id": "WRONG"})
    with pytest.raises(ReconciliationError, match="Stale candidate"):
        approve(service, generation=old)
    assert service.order("S1", "A")["settlements"] == []
    assert current(service) == []


def test_i_snapshot_failure_rolls_back_and_restart_preserves_bytes_and_decisions(service, clock, tmp_path):
    service.demo_seed()
    generation = service.order("S1", "A")["generation"]
    path = service.repository.path

    def fail():
        raise RuntimeError("Injected snapshot interruption")

    failing = Reconciliation(path, clock=clock, before_snapshot=fail)
    with pytest.raises(RuntimeError, match="Injected snapshot"):
        approve(failing, generation=generation, key="restart")
    with sqlite3.connect(path) as db:
        for table in ("approvals", "settlement_rows", "commands"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert current(service) == []
    assert service.order("S1", "A")["generation"] == generation

    approved = approve(service, generation=generation, key="restart")
    item = service.order("S1", "B")["cases"][0]
    reviewed = review(service, item, "start")
    expected = service.export_settlement("S1", "A", 1)
    output = tmp_path / "historical.json"
    subprocess.run([sys.executable, "-m", "reconciliation", "--db", str(path),
                    "export-settlement", "--site", "S1", "--order", "A", "--version", "1",
                    "--out", str(output)], check=True)
    assert output.read_bytes() == expected
    probe = """
import json
import sys
from reconciliation.cases import ROLES
from reconciliation.service import Reconciliation
path, generation, case_id, token, owner = sys.argv[1:]
service = Reconciliation(path)
repeated = service.approve('S1', 'A', generation=int(generation), key='restart',
                           actor=ROLES['Settlement'], reason='Evidence reconciles.')
reviewed = service.review(int(case_id), token=token, actor=owner, action='start',
                           reason='Verified synthetic evidence.', key=f'case-{case_id}-start')
print(json.dumps([repeated, reviewed, service.case(int(case_id))['state'],
                  len(service.order('S1', 'A')['settlements'])]))
"""
    replay = subprocess.check_output(
        [sys.executable, "-c", probe, str(path), str(generation), str(item["id"]),
         item["token"], ROLES[item["owner"]]], text=True
    )
    assert json.loads(replay) == [approved, reviewed, "IN_REVIEW", 1]


def test_i_busy_write_is_retryable_and_leaves_no_receipt(service, clock):
    peer = Reconciliation(service.repository.path, clock=clock, busy_ms=20)
    with service.repository.transaction(write=True):
        with pytest.raises(BusyWrite, match="Retry"):
            intake(peer, erp_template())
    assert service.orders() == []
    assert intake(peer, erp_template())["receipt"] == 1


def test_atomic_export_preserves_previous_artifact_on_failure(tmp_path, monkeypatch):
    destination = tmp_path / "actual.json"
    destination.write_bytes(b"previous")

    def fail(*args):
        raise OSError("Injected rename failure")

    monkeypatch.setattr("reconciliation.service.os.replace", fail)
    with pytest.raises(OSError, match="rename failure"):
        write_export(destination, b"new")
    assert destination.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [destination]
