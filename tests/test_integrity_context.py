import io
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient

from medika.analysis import decide, build_blank_decision
from medika.app import create_app
from medika.config import Settings
from medika.detector import LocalAIDetector, view_plan, native_detail_plan, inspect_ai_provenance, preprocess_region, INFERENCE_VERSION
from medika.directory import location_matches, EntityDirectory
from medika.documents import PreparedDocument
from medika.evaluation import prepare_manifest, write_private
from medika.locations import issuance_relationship
from medika.provider import ProviderError
from scripts.calibrate_detector import validate_rows
from test_baseline import result, TEXT, FakeProvider, FakeReader, upload_and_wait
from test_reliability import FakeDetector
from test_ocr_access import identity_settings, headers


def location_letter(header, issue):
    text = TEXT.replace("Tangerang Selatan", header) + f"\n{issue}, 2026-11-20"
    return result(facility_city=header, facility_address=f"Jl. Sehat No. 10, {header}",
                  issue_city=issue, transcribed_text=text)


@pytest.mark.parametrize("header,issue", [("Jakarta Selatan", "Jakarta"), ("Jaksel", "DKI Jakarta"),
                                         ("Jakarta Utara", "Jakarta"), ("Jakarta", "Jakarta Barat")])
def test_broader_issue_location_is_not_a_false_rejection(header, issue):
    decision = decide(location_letter(header, issue))
    assert decision["passed"] is True and decision["score"] == 92
    relationship = decision["verification_signals"]["issuer_location"]
    assert relationship["relation"] == "broader_region" and relationship["blocking"] is False


@pytest.mark.parametrize("header,issue", [("Jakarta Selatan", "Jakarta Pusat"), ("Jakarta Selatan", "Tangerang Selatan"),
                                         ("Kota Bogor", "Kabupaten Bogor"), ("Kota Contoh", "Kota Rekaan")])
def test_different_issue_context_is_a_supporting_note_without_inventing_branches(header, issue):
    decision = decide(location_letter(header, issue))
    check = next(c for c in decision["checks"] if c["code"] == "issuer_consistency")
    assert decision["passed"] is True
    assert check["status"] == "partial" and check["hard_fail"] is False
    assert "issuer_consistency" not in decision["failed_hard_gates"]


def test_strict_directory_identity_is_not_replaced_by_broader_location_policy(tmp_path):
    assert location_matches("Jakarta", "Jakarta Selatan") is False

    class MockLiveAdapter:
        def lookup(self, facility_name, city=None):
            return [{"official_name": "Klinik Contoh Medika", "city": "Jakarta Selatan", "province": "DKI Jakarta", "source": "google_places_live"}]

    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True), live_adapter=MockLiveAdapter())
    found = directory.verify(location_letter("Jakarta", "Jakarta"))
    assert found["facility_status"] == "matched_region"
    decision = decide(location_letter("Jakarta", "Jakarta"), {"directory_lookup": found})
    assert decision["passed"] is True
    assert "kota spesifik" in next(c for c in decision["checks"] if c["code"] == "facility_lookup")["detail"]


def test_reference_province_can_explain_a_broader_issue_label():
    found = issuance_relationship("Jawa Barat", "Bandung", reference_province="Jawa Barat")
    assert found["relation"] == "broader_region" and not found["blocking"]


def test_unmatched_reference_cannot_invent_a_parent_province_for_the_header():
    decision = decide(location_letter("Tangerang Selatan", "Jawa Barat"),
                      {"directory_lookup": {"facility_status": "matched_name_only",
                       "matched_record": {"official_name": "Klinik Contoh Medika", "city": "Bandung", "province": "Jawa Barat"}}})
    assert decision["verification_signals"]["issuer_location"]["relation"] != "broader_region"


def test_all_passing_and_failing_criteria_have_evidence_rule_and_impact():
    for decision in [decide(result()), decide(result(rest_days=0)), build_blank_decision()]:
        assert [c["code"] for c in decision["checks"]] == [e["code"] for e in decision["explanation"]]
        for explanation in decision["explanation"]:
            assert explanation["detail"] and explanation["rule"] and explanation["impact"]
            assert type(explanation["blocking"]) is bool and isinstance(explanation["evidence"], list)
            if explanation["status"] == "pass":
                assert explanation["action"] is None
    calculated = decide(result(rest_days=1, rest_end=None))
    explanation = next(e for e in calculated["explanation"] if e["code"] == "dates_valid")
    assert any(e["field"] == "rest_end" and e["reading"]["source"] == "calculated" for e in explanation["evidence"])


@pytest.mark.parametrize("size", [(1240, 1754), (1754, 1240), (300, 6000), (6000, 300), (384, 384), (1, 100)])
def test_area_plan_covers_edges_without_unbounded_inference_or_extra_votes(size):
    regions = [r for r in view_plan(*size) if r["role"] == "coverage"]
    assert len(regions) <= 25
    assert sum(r["weight"] for r in regions) == pytest.approx(1.)
    for x in np.linspace(0, 1, 23):
        for y in np.linspace(0, 1, 23):
            assert any(r["bbox"][0] <= x <= r["bbox"][2] and r["bbox"][1] <= y <= r["bbox"][3] for r in regions)


def test_region_preprocessing_does_not_crop_off_corner_evidence():
    image = Image.new("RGB", (500, 500), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 30, 30), fill="red")
    draw.rectangle((469, 469, 499, 499), fill="blue")
    arr = preprocess_region(image, [0, 0, 1, 1])
    assert arr.shape == (1, 3, 384, 384)
    pixels = arr[0].transpose(1, 2, 0) * np.array([.229, .224, .225]) + np.array([.485, .456, .406])
    assert ((pixels[..., 0] > .9) & (pixels[..., 1] < .1)).any()
    assert ((pixels[..., 2] > .9) & (pixels[..., 0] < .1)).any()


class Session:
    def __init__(self, values): self.values = iter(values)
    def get_inputs(self): return [type("Input", (), {"name": "pixels"})()]
    def run(self, _, inputs): return [np.array([next(self.values)], dtype=np.float32)]


def detector_fixture(tmp_path, values, size=(600, 900)):
    image = Image.new("RGB", size, "white")
    stream = io.BytesIO(); image.save(stream, "PNG")
    detector = LocalAIDetector(Settings(runtime=tmp_path))
    detector._session = Session(values)
    return detector, PreparedDocument(["unused"], "test", {}, 0, source_data=stream.getvalue())


def test_peak_overview_or_single_area_does_not_automatically_reject_a_document(tmp_path):
    plan = view_plan(600, 900)
    values = [12 if view["role"] == "overview" or index == 1 else -6 for index, view in enumerate(plan)]
    detector, prepared = detector_fixture(tmp_path, values)
    found = detector.analyze(prepared)
    assert found["pages"][0]["peak_region_score"] > .99
    assert found["score"] < .95
    assert decide(result(), {"ai_detection": found})["passed"] is True
    assert found["localization_available"] is False and found["inference_version"] == INFERENCE_VERSION


def test_consistent_ai_signal_across_coverage_regions_still_blocks(tmp_path):
    detector, prepared = detector_fixture(tmp_path, [5] * len(view_plan(600, 900)))
    found = detector.analyze(prepared)
    assert found["trigger_pages"] == [1]
    assert decide(result(), {"ai_detection": found})["passed"] is False


def test_invalid_area_output_is_a_processing_error(tmp_path):
    detector, prepared = detector_fixture(tmp_path, [float("nan")])
    with pytest.raises(ProviderError): detector.analyze(prepared)


def test_ai_area_preview_is_owner_scoped_and_uses_only_server_coordinates(tmp_path):
    settings = identity_settings(tmp_path)
    app = create_app(settings, provider=FakeProvider(), reader=FakeReader(), detector=FakeDetector())
    with TestClient(app) as client:
        client.headers.update(headers(settings, "user-a"))
        run = upload_and_wait(client)
        run_id = run["id"]
        stored = json.loads(app.state.store._records[run_id]["result"])
        stored["verification_signals"]["ai_detection"]["pages"] = [{"page": 1, "regions": [{"id": "region-1", "bbox": [.1, .1, .5, .5]}]}]
        app.state.store.update(run_id, result=json.dumps(stored))
        uri = f"/api/runs/{run_id}/ai-regions/1/region-1"
        assert client.get(uri).status_code == 200
        assert client.get(f"/api/runs/{run_id}/ai-regions/2/region-1").status_code == 404
        assert client.get(f"/api/runs/{run_id}/ai-regions/1/unknown").status_code == 404
        client.headers.update(headers(settings, "user-b"))
        assert client.get(uri).status_code == 404


def test_dataset_manifest_keeps_origins_and_business_labels_separate(tmp_path):
    (tmp_path / "images").mkdir(); (tmp_path / "images1").mkdir(); (tmp_path / "annotations").mkdir()
    image = Image.new("RGB", (600, 900), "white")
    image.save(tmp_path / "images/render.png"); image.save(tmp_path / "images1/copy.png")
    (tmp_path / "annotations/metadata.jsonl").write_text(json.dumps({"image_path": "images/render.png", "label": "invalid",
           "patient_name": "SECRET PATIENT", "doctor_name": "SECRET DOCTOR", "template_type": "fixture"}))
    rows, inventory = prepare_manifest(tmp_path)
    rendered = next(r for r in rows if r["image_origin"] == "script_rendered")
    scraped = next(r for r in rows if r["image_origin"] == "scraped_unverified")
    assert rendered["ai_generated"] is False and rendered["expected_pass"] is False
    assert rendered["code_assisted_by_ai"] is True
    assert scraped["ai_generated"] is None and scraped["provenance_verified"] is False
    assert rendered["group_id"] == scraped["group_id"]
    assert inventory["exact_duplicate_pairs"] == 1 and inventory["calibration_ready"] is False
    assert "SECRET" not in json.dumps(rows)
    output = tmp_path / "report.json"; write_private(output, inventory)
    assert output.stat().st_mode & 0o777 == 0o600


def test_calibration_cannot_label_ai_written_python_as_ai_generated_pixels():
    rows = [{"group_id": str(index), "ai_generated": ai, "split": split,
             "image_origin": "script_rendered", "provenance_verified": True}
            for index, (split, ai) in enumerate([("calibration", False), ("calibration", True), ("test", False), ("test", True)])]
    with pytest.raises(ValueError, match="Asal piksel"):
        validate_rows(rows)


def test_ai_provenance_detects_generative_markers_without_flagging_camera_c2pa(tmp_path):
    camera_c2pa = b"jumbc2padigitalCapture Sony Corporation"
    assert inspect_ai_provenance(camera_c2pa)["detected"] is False
    gemini_c2pa = b"c2pa.actions.v2 Created by Google Generative AI. trainedAlgorithmicMedia Added imperceptible SynthId watermark."
    detector, prepared = detector_fixture(tmp_path, [-6] * len(view_plan(600, 900)))
    prepared = PreparedDocument(["unused"], "test", {}, 0, source_data=prepared.source_data + gemini_c2pa)
    found = detector.analyze(prepared)
    assert found["ai_provenance"]["detected"] is True
    assert "google_generative_ai" in found["ai_provenance"]["signals"]
    decision = decide(result(), {"ai_detection": found})
    assert decision["passed"] is False
    assert next(c for c in decision["checks"] if c["code"] == "ai_detection")["hard_fail"] is True


def test_native_detail_grid_catches_high_res_ai_without_single_patch_false_positive(tmp_path):
    coverage = view_plan(2400, 1600)
    details = native_detail_plan(2400, 1600)
    assert len(details) == 9
    single_peak_values = [-5.0] * len(coverage) + [8.0] + [-5.0] * (len(details) - 1)
    detector, prepared = detector_fixture(tmp_path, single_peak_values, size=(2400, 1600))
    found_single = detector.analyze(prepared)
    assert found_single["native_detail_max_score"] < 0.1
    assert decide(result(), {"ai_detection": found_single})["passed"] is True

    two_patch_ai_values = [-5.0] * len(coverage) + [-5.0, 5.0, 5.0, -5.0, -5.0, -5.0, -5.0, -5.0, -5.0]
    detector2, prepared2 = detector_fixture(tmp_path, two_patch_ai_values, size=(2400, 1600))
    found_ai = detector2.analyze(prepared2)
    assert found_ai["native_detail_max_score"] > 0.99
    assert found_ai["score"] >= 0.95
    assert decide(result(), {"ai_detection": found_ai})["passed"] is False


def test_dataset_manifest_supports_generate_ai_origin(tmp_path):
    (tmp_path / "generate_ai").mkdir()
    Image.new("RGB", (600, 900), "white").save(tmp_path / "generate_ai/gemini.jpg")
    rows, inventory = prepare_manifest(tmp_path)
    assert inventory["verified_generative_ai"] == 1
    assert rows[0]["image_origin"] == "generative_ai"
    assert rows[0]["ai_generated"] is True and rows[0]["provenance_verified"] is True
