"""Verify automatic processing after selecting a synthetic file, then delete it."""
import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

root = Path(__file__).resolve().parents[1]
base = os.environ.get("MEDIKA_QA_URL", "http://127.0.0.1:8096")
errors = []
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base, wait_until="networkidle")
    assert page.locator("#connection").count() == 0
    assert page.locator(".brandbar").count() == 0
    assert page.locator("#connection-notice").is_hidden()
    initial = len(page.request.get(base + "/api/runs").json()["runs"])
    run_id = None
    try:
        with page.expect_response(lambda r: r.request.method == "POST" and r.url == base + "/api/runs") as upload:
            page.locator("#file-input").set_input_files(str(root / "samples/contoh-bukti-pembayaran.png"))
        assert upload.value.status == 202
        run_id = upload.value.json()["id"]
        expect(page.locator("#result-badge")).to_have_text("Not passed", timeout=180000)
        assert page.locator("#file-preview").is_visible()
        assert page.locator("#result-content").get_by_text("Receipt", exact=True).is_visible()
        record = page.request.get(base + "/api/runs/" + run_id).json()
        assert record["model"] == "qwen-38" and record["metrics"]["model_called"]
        assert record["result"]["authenticity"] == "not_verified"
        assert record["result"]["passed"] is False
        assert page.locator("#ocr-text").text_content() == (record.get("ocr_text") or record["result"]["fields"].get("transcribed_text") or "No extracted text is available.")
        assert page.get_by_text("Lihat rincian", exact=True).count() == 0
        for width in [1440, 768, 390, 320]:
            page.set_viewport_size({"width": width, "height": 1000})
            assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
            assert not page.evaluate("document.documentElement.scrollHeight > innerHeight")
            if width <= 650:
                page.get_by_role("tab", name="Extracted text", exact=True).click()
                expect(page.locator("#ocr-panel")).to_be_visible()
                page.get_by_role("tab", name="Check result", exact=True).click()
                expect(page.get_by_role("heading", name="Did not pass checks", exact=True)).to_be_visible()
        page.get_by_role("button", name="Delete result", exact=True).click()
        expect(page.get_by_role("dialog", name="Delete this file and result?", exact=True)).to_be_visible()
        page.get_by_role("button", name="Delete file", exact=True).click()
        expect(page.get_by_role("heading", name="Check a sick leave letter", exact=True)).to_be_visible()
        assert len(page.request.get(base + "/api/runs").json()["runs"]) == initial
        run_id = None
        assert not errors, errors
    finally:
        if run_id:
            record = page.request.get(base + "/api/runs/" + run_id).json()
            if record.get("state") in {"completed", "failed"}:
                page.request.delete(base + "/api/runs/" + run_id, headers={"X-Medika-Request": "dashboard", "Origin": base})
        browser.close()
print(json.dumps({"automatic_upload": "passed", "actual_model_result": "passed", "server_verdict_preserved": "passed", "original_text_preserved": "passed", "responsive_result": "passed", "confirmed_delete": "passed", "console_errors": errors}))
