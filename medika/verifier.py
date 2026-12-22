from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from pydantic import ValidationError

from .analysis import Extracted, build_blank_decision, build_unreadable_decision, decide
from .evidence import ground_extraction, supported
from .detector import LocalAIDetector
from .ocr import IndependentOCR
from .config import Settings
from .directory import EntityDirectory
from .documents import DocumentError, DocumentReader, PreparedDocument, inspect_document
from .provider import BaselineProvider, ProviderError
from .reading import ReadingPatch, apply_reading_patch, reading_views, retry_fields


def _accumulate_metrics(acc: dict[str, Any], step: dict[str, Any]) -> None:
    for key in ("input_tokens", "output_tokens", "reasoning_tokens", "pages_sent"):
        val = step.get(key)
        if type(val) is int and type(acc.get(key)) is int:
            acc[key] += val
        elif val is None and key in acc:
            acc[key] = None


_DIRECTORY_FIELDS = ("document_type", "facility_name", "facility_city", "facility_address", "issue_city", "doctor_name", "sip_number", "letter_number")


def _directory_key(fields: dict) -> tuple:
    return tuple(fields.get(key) for key in _DIRECTORY_FIELDS)


def _start_directory(work: dict, directory, fields: dict, qr_decode, *, search_provider: str | None = None) -> None:
    snapshot = dict(fields)

    def lookup():
        started = time.monotonic()
        if search_provider is not None and hasattr(directory, "has_provider"):
            return directory.verify(snapshot, qr_decode, provider=search_provider), round((time.monotonic() - started) * 1000)
        return directory.verify(snapshot, qr_decode), round((time.monotonic() - started) * 1000)

    work["directory_future"] = work["pool"].submit(lookup)
    work["directory_key"] = _directory_key(fields)


def evaluate_prepared_document(prepared, provider, directory, *, on_analyzing=None,
                               on_checking=None, detector=None, ocr=None, search_provider: str | None = None):
    """Overlap pixel-only work with the model; final policy still runs on complete results."""
    if prepared.signals.get("is_blank"):
        return build_blank_decision(prepared.signals), {"preprocess_ms": prepared.preprocess_ms, "model_called": False}
    if (prepared.signals.get("quality") or {}).get("readable") is False:
        return build_unreadable_decision(prepared.signals), {"preprocess_ms": prepared.preprocess_ms, "model_called": False}
    settings = getattr(directory, "settings", None)
    if detector is None:
        if settings is None:
            raise ProviderError("Konfigurasi detektor server belum tersedia.")
        detector = LocalAIDetector(settings)
    if ocr is None and settings is not None:
        ocr = IndependentOCR(settings)
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="medika-verify") as pool:
        work = {"pool": pool, "ai_future": pool.submit(detector.analyze, prepared),
                "ocr_future": pool.submit(ocr.extract, prepared) if ocr is not None and callable(getattr(ocr, "extract", None)) and callable(getattr(ocr, "compare", None)) else None,
                "directory_future": None, "directory_key": None}
        return _evaluate_prepared_document(prepared, provider, directory, on_analyzing=on_analyzing,
                                           on_checking=on_checking, detector=detector, ocr=ocr, work=work,
                                           search_provider=search_provider)


def _evaluate_prepared_document(
    prepared: PreparedDocument,
    provider: BaselineProvider | Any,
    directory: EntityDirectory | Any,
    *,
    on_analyzing: Callable[[], None] | None = None,
    on_checking: Callable[[], None] | None = None,
    detector: Any = None,
    ocr: Any = None,
    work: dict,
    search_provider: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The same page/evidence pipeline is used for uploads, boolean API, and evaluation."""
    if prepared.signals.get("is_blank"):
        return build_blank_decision(prepared.signals), {
            "preprocess_ms": prepared.preprocess_ms,
            "model_called": False,
        }

    if (prepared.signals.get("quality") or {}).get("readable") is False:
        return build_unreadable_decision(prepared.signals), {
            "preprocess_ms": prepared.preprocess_ms, "model_called": False,
        }

    if on_analyzing:
        on_analyzing()

    per_page = prepared.signals.get("per_page") or []
    pages: list[dict[str, Any]] = []
    agg_metrics: dict[str, Any] = {
        "model_ms": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "pages_sent": 0,
        "preprocess_ms": prepared.preprocess_ms,
        "model_called": False,
        "reading_retry_calls": 0,
        "first_read_model_ms": 0,
        "reread_model_ms": 0,
        "local_work_overlapped": True,
        "directory_early_started": False,
    }
    for idx, uri in enumerate(prepared.images):
        page_sig = dict(per_page[idx]) if idx < len(per_page) and isinstance(per_page[idx], dict) else {}
        if page_sig.get("is_blank"):
            continue
        raw, step_metrics = provider.analyze([uri])
        agg_metrics["model_called"] = True
        agg_metrics["model_ms"] += int(step_metrics.get("model_ms") or 0)
        agg_metrics["first_read_model_ms"] += int(step_metrics.get("model_ms") or 0)
        _accumulate_metrics(agg_metrics, step_metrics)
        # Validate every response before it can reach a directory adapter.
        try:
            validated = Extracted.model_validate(raw).model_dump()
        except ValidationError:
            raise ProviderError("Informasi dari model tidak sesuai kontrak pemeriksaan. Tidak ada keputusan surat.") from None
        clean, page_evidence, issues = ground_extraction(validated)
        retry_info = {"attempted": False, "fields": [], "conflicts": []}
        targets = retry_fields(validated, clean, page_evidence) if clean["document_type"] == "sick_letter" else []
        if len(prepared.images) == 1 and clean.get("facility_name") and not any(key in targets for key in _DIRECTORY_FIELDS):
            _start_directory(work, directory, clean, prepared.signals.get("qr_decode"), search_provider=search_provider)
            agg_metrics["directory_early_started"] = True
        if targets and callable(getattr(provider, "reread_fields", None)):
            extraction = work["ocr_future"].result() if work["ocr_future"] is not None and work["ocr_future"].done() else None
            context = {key: clean.get(key) for key in ("facility_name", "facility_city", "raw_issue_date", "raw_rest_start", "raw_rest_end", "rest_days")
                       if key.removeprefix("raw_") not in targets and clean.get(key) is not None}
            patch, retry_metrics = provider.reread_fields(
                reading_views(prepared, idx + 1, targets, (extraction or {}).get("entries")), targets, context=context)
            try:
                patch = ReadingPatch.model_validate(patch)
            except ValidationError:
                raise ProviderError("Koreksi pembacaan model tidak sesuai format. Tidak ada keputusan surat.") from None
            validated = apply_reading_patch(validated, patch, targets)
            clean, _, issues = ground_extraction(validated)
            retry_info = {"attempted": True, "fields": targets, "conflicts": [], "mode": "targeted_patch"}
            agg_metrics["reading_retry_calls"] += 1
            agg_metrics["model_ms"] += int(retry_metrics.get("model_ms") or 0)
            agg_metrics["reread_model_ms"] += int(retry_metrics.get("model_ms") or 0)
            _accumulate_metrics(agg_metrics, retry_metrics)
        elif targets and callable(getattr(provider, "reread", None)):
            retry_raw, retry_metrics = provider.reread(reading_views(prepared, idx + 1, targets), targets)
            agg_metrics["reading_retry_calls"] += 1
            agg_metrics["model_ms"] += int(retry_metrics.get("model_ms") or 0)
            agg_metrics["reread_model_ms"] += int(retry_metrics.get("model_ms") or 0)
            _accumulate_metrics(agg_metrics, retry_metrics)
            try:
                retry_raw = Extracted.model_validate(retry_raw).model_dump()
            except ValidationError:
                raise ProviderError("Pembacaan ulang model tidak sesuai format. Tidak ada keputusan surat.") from None
            # A crop-focused second look must not erase an unrelated, already readable field.
            restored = False
            for key in Extracted.model_fields:
                if key.removeprefix("raw_") in targets or key in {"summary", "uncertainties", "reading_notes"}:
                    continue
                if retry_raw.get(key) is None and validated.get(key) is not None:
                    retry_raw[key] = validated[key]
                    restored = True
            if restored:
                retry_raw["transcribed_text"] = "\n".join(dict.fromkeys((retry_raw["transcribed_text"], validated["transcribed_text"])))
                if len(retry_raw["transcribed_text"]) > 8000:
                    raise ProviderError("Gabungan bacaan ulang melampaui kapasitas teks. Tidak ada keputusan surat.")
            retry_clean, _, retry_issues = ground_extraction(retry_raw)
            changed = [key for key in ("patient_name", "issue_date", "rest_start", "rest_end", "rest_days")
                       if key not in targets and clean.get(key) is not None and retry_clean.get(key) is not None
                       and clean[key] != retry_clean[key]]
            retry_info = {"attempted": True, "fields": targets, "conflicts": changed}
            validated, clean, issues = retry_raw, retry_clean, retry_issues
        pages.append({"page": idx + 1, "raw": validated, "clean": clean, "issues": issues, "retry": retry_info})

    if on_checking:
        on_checking()
    decision_started = time.monotonic()
    if not pages:
        return build_blank_decision(prepared.signals), agg_metrics
    main = [page for page in pages if page["clean"]["document_type"] == "sick_letter"]
    selected = main or pages[:1]
    conflicts: list[str] = []
    for page in selected:
        for key in page["retry"]["conflicts"]:
            conflicts.append(f"Bacaan {key} berbeda antara pembacaan awal dan ulang pada halaman {page['page']}.")
    names = {"".join(p["clean"]["patient_name"].casefold().split()) for p in pages if p["clean"].get("patient_name")}
    if len(names) > 1:
        conflicts.append("Nama pasien berbeda antarhalaman; satu unggahan harus memuat satu pasien.")
    for page in pages:
        if main and page["clean"]["document_type"] in {"other", "unknown", "blank_form", "health_letter"}:
            conflicts.append(f"Halaman {page['page']} tidak dapat dikaitkan dengan surat sakit secara pasti.")
    merged = dict(selected[0]["raw"])
    merged["transcribed_text"] = "\n".join(p["raw"]["transcribed_text"] for p in selected)
    if len(merged["transcribed_text"]) > 8000:
        raise ProviderError("Teks gabungan melampaui kapasitas pemeriksaan. Pisahkan dokumen per surat.")
    for key in ("patient_name", "doctor_name", "facility_name", "issue_date", "rest_start", "rest_end", "rest_days", "letter_number"):
        values = {str(p["clean"][key]).casefold() for p in selected if p["clean"].get(key) is not None}
        if len(values) > 1:
            conflicts.append(f"Informasi {key} bertentangan antarhalaman surat sakit.")
    for key in Extracted.model_fields:
        if key in {"transcribed_text", "summary", "document_type", "uncertainties", "reading_notes", "image_quality", "cropped_critical_area"}:
            continue
        values = [p["raw"].get(key) for p in selected if p["raw"].get(key) is not None]
        if key in {"has_signature", "has_qr_code", "has_stamp"}:
            merged[key] = True if True in values else False if False in values else None
        elif values:
            merged[key] = values[0]
    merged["uncertainties"] = list(dict.fromkeys(u for p in selected for u in p["raw"]["uncertainties"]))[:12]
    merged["reading_notes"] = [note for p in selected for note in p["raw"]["reading_notes"]][:12]
    merged["image_quality"] = next((p["raw"]["image_quality"] for p in selected if p["raw"]["image_quality"] != "clear"), "clear")
    merged["cropped_critical_area"] = any(p["raw"]["cropped_critical_area"] for p in selected)
    clean, provenance, _ = ground_extraction(merged)
    selected_pages = [p["page"] for p in selected]
    if work["directory_future"] is None or work["directory_key"] != _directory_key(clean):
        _start_directory(work, directory, clean, prepared.signals.get("qr_decode"), search_provider=search_provider)
    if work["ocr_future"] is not None:
        extraction = work["ocr_future"].result()
        ocr_result = ocr.compare(extraction, clean, provenance, selected_pages)
        agg_metrics["ocr_extraction_ms"] = extraction.get("elapsed_ms", 0)
    else:
        ocr_result = ocr.crosscheck(prepared, clean, provenance, selected_pages) if ocr else {"enabled": False, "status": "disabled"}
    dir_lookup, directory_ms = work["directory_future"].result()
    ai = work["ai_future"].result()
    signals = {**prepared.signals, "directory_lookup": dir_lookup, "ai_detection": ai,
               "qr_readable": {"detected": any(bool((per_page[p["page"] - 1].get("qr_readable") or {}).get("detected"))
                                              for p in selected if p["page"] <= len(per_page)),
                             "scope": "primary_pages_payload_readable_not_issuer_authentication"},
               "independent_ocr": ocr_result,
               "document_conflicts": conflicts,
               "reading_retry": {"attempted": any(p["retry"]["attempted"] for p in selected),
                                 "pages": [{"page": p["page"], **p["retry"]} for p in selected if p["retry"]["attempted"]]},
               "evidence_issues": [issue for p in selected for issue in p["issues"]]}
    decision = decide(merged, signals)
    for item in decision.get("evidence", {}).values():
        if item.get("quote"):
            item["pages"] = [p["page"] for p in selected if supported(item["quote"], p["raw"]["transcribed_text"])]
    for key, finding in ocr_result.get("fields", {}).items():
        if key in decision.get("evidence", {}):
            decision["evidence"][key]["ocr"] = finding
    decision["page_results"] = [{"page": p["page"], "document_type": p["clean"]["document_type"],
                                 "role": "primary" if p in selected else "attachment"} for p in pages]
    decision["pages_checked"] = len(prepared.images)
    agg_metrics["ai_detection_ms"] = ai.get("elapsed_ms", 0)
    agg_metrics["directory_ms"] = directory_ms
    agg_metrics["independent_ocr_ms"] = ocr_result.get("elapsed_ms", 0)
    agg_metrics["decision_ms"] = round((time.monotonic() - decision_started) * 1000)
    return decision, agg_metrics


def analyze_sick_letter(
    image_path: str | Path,
    *,
    settings: Settings | None = None,
    provider: BaselineProvider | None = None,
    reader: DocumentReader | None = None,
    directory: EntityDirectory | None = None,
    detector: Any = None,
    ocr: Any = None,
    search_provider: str | None = None,
) -> dict[str, Any]:
    """Run the full Medika inspection pipeline on a local image/PDF path and return the decision payload."""
    started = time.monotonic()
    path = Path(image_path)
    if not path.is_file():
        raise DocumentError("Berkas dokumen tidak ditemukan atau bukan file yang dapat dibaca.")
    active_settings = settings or Settings.load()
    data = path.read_bytes()
    document = inspect_document(data, active_settings)
    active_reader = reader or DocumentReader()
    prepared = active_reader.read(data, document)
    active_provider = provider or BaselineProvider(active_settings)
    active_directory = directory or EntityDirectory(active_settings)
    decision, metrics = evaluate_prepared_document(prepared, active_provider, active_directory,
                                                  detector=detector or LocalAIDetector(active_settings),
                                                  ocr=ocr or IndependentOCR(active_settings),
                                                  search_provider=search_provider)
    decision["metrics"] = metrics
    metrics["total_ms"] = round((time.monotonic() - started) * 1000)
    return decision


def check_sick_letter(
    image_path: str | Path,
    *,
    settings: Settings | None = None,
    provider: BaselineProvider | None = None,
    reader: DocumentReader | None = None,
    directory: EntityDirectory | None = None,
    detector: Any = None,
    ocr: Any = None,
    search_provider: str | None = None,
) -> bool:
    """Inspect a local image/PDF path and return a strict boolean pass/fail result.

    Raises DocumentError or ProviderError on file, network, or schema failures instead of returning False.
    """
    decision = analyze_sick_letter(
        image_path,
        settings=settings,
        provider=provider,
        reader=reader,
        directory=directory,
        detector=detector,
        ocr=ocr,
        search_provider=search_provider,
    )
    return bool(decision["passed"])
