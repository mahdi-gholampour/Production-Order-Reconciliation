import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest
from playwright.sync_api import Error, expect, sync_playwright

from conftest import PERIOD


ROOT = Path(__file__).resolve().parents[1]


def verify_executable(path):
    candidate = Path(path).expanduser().resolve(strict=True)
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        raise ValueError(f"{candidate} is not an executable file")
    version = subprocess.run([str(candidate), "--version"], check=True, capture_output=True,
                             text=True, timeout=15).stdout.strip()
    if "chrom" not in version.lower():
        raise ValueError(f"{candidate} did not identify itself as Chromium")
    return candidate, version


@pytest.fixture(scope="session")
def chromium():
    with sync_playwright() as playwright:
        override = os.getenv("RECONCILIATION_BROWSER_EXECUTABLE")
        require_managed = os.getenv("RECONCILIATION_REQUIRE_MANAGED_BROWSER") == "1"
        installed = Path(playwright.chromium.executable_path)
        diagnostics = []
        if override and not require_managed:
            path, label = verify_executable(override)
            browser = playwright.chromium.launch(headless=True, executable_path=str(path))
            origin = "verified override"
        else:
            browser = None
            if installed.is_file() or require_managed:
                try:
                    path, label = verify_executable(installed)
                    browser = playwright.chromium.launch(headless=True, executable_path=str(path))
                    origin = "Playwright-managed Chromium"
                except (Error, OSError, ValueError, subprocess.SubprocessError) as error:
                    diagnostics.append(f"Playwright-managed Chromium: {error}")
            if browser is None and not require_managed and (system := shutil.which("chromium")):
                path, label = verify_executable(system)
                browser = playwright.chromium.launch(headless=True, executable_path=str(path))
                origin = "Chromium on PATH"
            if browser is None:
                pytest.fail("Chromium is unavailable. " + " ".join(diagnostics))
        evidence = {"browser_version": browser.version, "browser_binary_version": label,
                    "browser_origin": origin, "browser_path": str(path)}
        print(f"{origin}: {label} (protocol version {browser.version})")
        try:
            yield browser, evidence
        finally:
            browser.close()


def cli(db, *args):
    return [sys.executable, "-m", "reconciliation", "--db", str(db), *map(str, args)]


@pytest.fixture
def local_app(tmp_path):
    db = tmp_path / "demo.sqlite3"
    subprocess.run(cli(db, "demo-seed"), cwd=ROOT, check=True, capture_output=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with (tmp_path / "server.log").open("w+") as log:
        process = subprocess.Popen(cli(db, "serve", "--host", "127.0.0.1", "--port", port),
                                   cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    with urlopen(url + "/", timeout=1) as response:
                        if response.status == 200:
                            break
                except (URLError, OSError):
                    time.sleep(.05)
            else:
                log.seek(0)
                pytest.fail(f"Loopback CLI server did not start. {log.read()}")
            yield url, db
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@pytest.mark.parametrize(("name", "width", "height"), [
    ("desktop", 1440, 900),
    ("mobile", 390, 844),
])
def test_j_local_web_review_and_file_contract(local_app, chromium, tmp_path, name, width, height):
    browser, metadata = chromium
    url, db = local_app
    evidence = Path(os.getenv("RECONCILIATION_EVIDENCE_DIR", str(tmp_path / "evidence")))
    evidence.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(viewport={"width": width, "height": height}, accept_downloads=True)
    page = context.new_page()
    seen = []

    def capture(state):
        path = f"{name}-{state}.png"
        page.screenshot(path=evidence / path, animations="disabled")
        seen.append(path)

    def verify_viewport():
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")

    try:
        page.goto(url)
        expect(page.get_by_role("heading", name="Exception queue")).to_be_visible()
        page.keyboard.press("Tab")
        expect(page.get_by_role("link", name="Skip to content")).to_be_focused()
        verify_viewport()
        capture("exception-queue")
        page.get_by_role("link", name="Orders", exact=True).click()
        page.get_by_role("link", name="Order A", exact=True).click()
        expect(page.get_by_text("Ready for approval")).to_be_visible()
        expect(page.get_by_text("985.000 kg", exact=True)).to_be_visible()
        page.get_by_role("link", name="MES:A1", exact=True).first.click()
        expect(page.get_by_role("heading", name="MES:A1")).to_be_visible()
        expect(page.get_by_text("2026-11-18T08:10:00Z", exact=True)).to_be_visible()
        expect(page.get_by_text("2026-11-18T08:11:00Z", exact=True)).to_be_visible()
        expect(page.get_by_text("0.600125", exact=False).first).to_be_visible()
        verify_viewport()
        page.get_by_role("link", name="Order A").click()
        page.get_by_label("Simulated approver").select_option(label="Settlement Supervisor Leila")
        page.get_by_label("Decision reason").fill("Traced mixed-unit actuals to the batch sources.")
        page.get_by_role("button", name="Approve settlement").scroll_into_view_if_needed()
        capture("ready-decision")
        page.get_by_role("button", name="Approve settlement").click()
        expect(page.get_by_role("status")).to_contain_text("Settlement approved")
        expect(page.get_by_text("Accepted v1", exact=True)).to_be_visible()
        verify_viewport()
        capture("approved-order")
        page.get_by_role("link", name="Get the current period export").click()
        page.get_by_label("ERP period (YYYY-MM)").fill(PERIOD)
        with page.expect_download() as downloaded:
            page.get_by_role("button", name="Download current file").click()
        download = downloaded.value
        assert download.suggested_filename == "accepted_actual.v1.json"
        current = Path(download.path()).read_bytes()
        rows = json.loads(current)["rows"]
        assert [(row["order_id"], row["settlement_version"], row["good_kg"], row["scrap_kg"], row["consumed_kg"])
                for row in rows] == [("A", 1, "985.000", "30.000", "1040.000")]
        assert rows[0]["mes_batch_message_ids"] == ["A1", "A2"]
        assert rows[0]["mes_line_complete_message_id"] == "A-CLOSE"
        assert rows[0]["erp_message_id"] == "ERP-A-1-10"
        output = tmp_path / "accepted_actual.v1.json"
        subprocess.run(cli(db, "export-current", "--period", PERIOD, "--out", output),
                       cwd=ROOT, check=True)
        assert current == output.read_bytes()

        page.get_by_role("link", name="Exceptions", exact=True).click()
        page.get_by_role("link", name="Good output shortfall", exact=True).click()
        expect(page.get_by_role("heading", name="Good output shortfall")).to_be_visible()
        expect(page.get_by_text("Production Reviewer Sara", exact=False).first).to_be_visible()
        page.get_by_role("link", name="MES:B1", exact=True).click()
        expect(page.get_by_role("heading", name="MES:B1")).to_be_visible()
        expect(page.get_by_text("2026-11-18T08:33:00Z", exact=True)).to_be_visible()
        verify_viewport()
        capture("blocked-source")
        page.get_by_role("link", name="Order B").click()
        expect(page.get_by_text("Blocked", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Approve settlement")).to_be_disabled()
        payload = {field: page.locator(f'input[name="{field}"]').input_value()
                   for field in ("csrf", "generation", "key")}
        payload.update(actor="Settlement Supervisor Leila", reason="Exercise the server-side approval gate.")
        refused = page.request.post(url + "/orders/S1/B/approve", form=payload)
        assert refused.status == 409
        assert "Approval blocked" in refused.text()
        assert "2 linked case(s) require resolution." in refused.text()
        assert page.request.get(url + f"/exports/current?period={PERIOD}").body() == current
        capture("blocked-order")

        git = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        (evidence / f"{name}-evidence.json").write_text(json.dumps({
            **metadata, "commit": git, "viewport": {"width": width, "height": height},
            "browser_screenshots": seen, "approved_order": "S1/A",
            "server_refused_order": "S1/B", "refused_http_status": refused.status,
            "export_matches_cli": True,
        }, indent=2) + "\n", encoding="utf-8")
    finally:
        context.close()
