import json
import subprocess
import sys

from conftest import FIXTURES


def invoke(db, *args, check=True):
    return subprocess.run([sys.executable, "-m", "reconciliation", "--db", str(db), *map(str, args)],
                          capture_output=True, text=True, check=check)


def test_cli_seed_replay_import_and_export(tmp_path):
    db = tmp_path / "demo.sqlite3"
    initial = json.loads(invoke(db, "demo-seed").stdout)
    repeated = json.loads(invoke(db, "demo-seed").stdout)
    assert len(initial) == len(repeated) == 7
    assert {r["outcome"] for r in initial} == {"applied"}
    assert {r["outcome"] for r in repeated} == {"replay"}
    for kind, file_name in (("erp", "erp_order_lines.v1.csv"), ("mes", "mes_events.v1.jsonl")):
        result = invoke(db, f"ingest-{kind}", FIXTURES / "A" / file_name)
        assert all(r["outcome"] == "replay" for r in json.loads(result.stdout))
    artifact = tmp_path / "accepted_actual.v1.json"
    invoke(db, "export-current", "--period", "2026-11", "--out", artifact)
    baseline = artifact.read_bytes()
    assert json.loads(baseline)["rows"] == []
    failed = invoke(db, "export-current", "--period", "2026-13", "--out", artifact, check=False)
    assert failed.returncode == 1 and "valid YYYY-MM" in failed.stderr
    assert artifact.read_bytes() == baseline
    failed = invoke(db, "export-settlement", "--site", "S1", "--order", "A",
                    "--version", "1", "--out", artifact, check=False)
    assert failed.returncode == 1 and "Unknown settlement" in failed.stderr
    assert artifact.read_bytes() == baseline


def test_cli_serve_rejects_non_loopback(tmp_path):
    failed = invoke(tmp_path / "demo.sqlite3", "serve", "--host", "0.0.0.0", check=False)
    assert failed.returncode == 2 and "loopback" in failed.stderr
