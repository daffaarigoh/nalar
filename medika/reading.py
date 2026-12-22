"""Field-specific reading notes and bounded second looks at the same page."""
from __future__ import annotations

import base64
import io
import re
from typing import Literal

from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field


class ReadingNote(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    field: Literal["patient_name", "doctor_name", "facility_name", "facility_address", "facility_city",
                   "issue_city", "letter_number", "sip_number", "diagnosis", "issue_date", "rest_start",
                   "rest_end", "rest_days", "sick_statement", "authorization", "other"]
    reason: Literal["unclear_handwriting", "missing_year", "incomplete_format", "not_present", "other"]
    detail: str = Field(max_length=400)


class FieldReading(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    field: Literal["patient_name", "doctor_name", "facility_name", "issue_date", "rest_start",
                   "rest_end", "rest_days", "sick_statement", "authorization", "image_quality"]
    status: Literal["readable", "unclear", "absent"]
    quote: str | None = Field(max_length=400)
    detail: str = Field(max_length=200)


class ReadingPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    transcribed_text: str = Field(max_length=2000)
    readings: list[FieldReading] = Field(max_length=10)
    image_quality: Literal["clear", "blurry", "dark_or_glare", "cropped"] | None
    has_signature: bool | None
    has_qr_code: bool | None
    has_stamp: bool | None


_LABELS = {"patient_name": "nama pasien", "doctor_name": "nama dokter", "facility_name": "nama fasilitas",
           "issue_date": "tanggal terbit", "rest_start": "tanggal mulai", "rest_end": "tanggal selesai",
           "rest_days": "durasi istirahat", "sick_statement": "keterangan sakit", "authorization": "pengesahan"}
_LEGACY_FIELDS = ((r"nama\s*(?:pasien|patient)|patient\s*name|identitas\s*pasien", "patient_name"),
                  (r"nama\s*(?:dokter|doctor)|doctor\s*name", "doctor_name"),
                  (r"tanggal\s*(?:mulai|awal)|rest.start", "rest_start"),
                  (r"tanggal\s*(?:selesai|akhir)|rest.end", "rest_end"),
                  (r"tanggal\s*(?:terbit|surat)|issue.date", "issue_date"),
                  (r"durasi|jumlah\s*hari", "rest_days"), (r"diagnos", "diagnosis"),
                  (r"alamat", "facility_address"), (r"nama\s*(?:fasilitas|klinik|rumah sakit)", "facility_name"))


def reading_assessment(raw: dict, evidence: dict) -> dict:
    notes = [dict(note) for note in raw.get("reading_notes", [])]
    typed_fields = {note["field"] for note in notes}
    for detail in raw.get("uncertainties", []):
        matched = [field for pattern, field in _LEGACY_FIELDS if re.search(pattern, detail, re.I)]
        if not matched:
            matched = ["other"]
        for field in matched:
            if field not in typed_fields:
                reason = ("not_present" if re.search(r"tidak (?:tercantum|dicantumkan|ada)|not present|not provided", detail, re.I)
                          else "missing_year" if re.search(r"tahun|year", detail, re.I) else "other")
                notes.append({"field": field, "reason": reason, "detail": detail})
    critical = {"patient_name", "issue_date", "rest_start", "rest_end", "rest_days", "sick_statement", "authorization"}
    uncertain_fields = {note["field"] for note in notes}
    if not raw.get("facility_name") or "facility_name" in uncertain_fields:
        critical.add("doctor_name")
    if not raw.get("doctor_name") or "doctor_name" in uncertain_fields:
        critical.add("facility_name")
    resolved, blocking, supporting = [], [], []
    for note in notes:
        source = evidence.get(note["field"], {})
        if note["reason"] in {"missing_year", "incomplete_format"} and raw.get(note["field"]) and source.get("source") in {"transcription", "contextual", "calculated"}:
            resolved.append(note)
        elif note["reason"] == "not_present":
            supporting.append(note)
        elif note["field"] in critical:
            blocking.append(note)
        else:
            supporting.append(note)
    return {"blocking": blocking, "supporting": supporting, "resolved": resolved}


def retry_fields(raw: dict, clean: dict, evidence: dict) -> list[str]:
    assessment = reading_assessment(raw, evidence)
    fields = {note["field"] for note in assessment["blocking"]}
    # Missing values alone do not mean that another model request can recover them.
    if raw.get("image_quality") in {"blurry", "dark_or_glare"} and not raw.get("cropped_critical_area"):
        fields.add("image_quality")
    return sorted(fields)


def reading_views(prepared, page: int, fields: list[str], entries: list[dict] | None = None) -> list[str]:
    from .ocr import page_image

    image = page_image(prepared, page)
    overview = image.copy()
    overview.thumbnail((900, 900), Image.Resampling.LANCZOS)
    views = [overview]
    boxes = []
    if "patient_name" in fields:
        boxes.append((0, .12, 1, .68))
    if "facility_name" in fields:
        boxes.append((0, 0, 1, .35))
    if any(field in fields for field in ("issue_date", "rest_start", "rest_end", "rest_days", "sick_statement")):
        boxes.append((0, .30, 1, .95))
    if any(field in fields for field in ("doctor_name", "authorization")):
        boxes.append((0, .55, 1, 1))
    if "image_quality" in fields:
        boxes.append((0, 0, 1, 1))
    # Use one crop containing the affected regions, plus a small overview for context.
    anchors = {"patient_name": r"\b(?:nama|patient|name)\b", "issue_date": r"\b(?:tanggal|tgl|jakarta|depok|tangerang)\b",
               "rest_start": r"\b(?:mulai|dari|from)\b", "rest_end": r"\b(?:sampai|hingga|until)\b",
               "rest_days": r"\b(?:hari|days|istirahat)\b"}
    hits = [row["bbox"] for row in entries or [] if row.get("page") == page
            and any(re.search(anchors[field], row.get("text", ""), re.I) for field in fields if field in anchors)]
    if hits and len(hits) <= 8:
        boxes = [(max(0, min(b[0] for b in hits)-.08), max(0, min(b[1] for b in hits)-.05),
                  min(1, max(b[2] for b in hits)+.08), min(1, max(b[3] for b in hits)+.05))]
    elif boxes:
        boxes = [(min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))]
    for left, top, right, bottom in boxes[:1]:
        crop = image.crop((int(left * image.width), int(top * image.height),
                           int(right * image.width), int(bottom * image.height)))
        crop = ImageOps.autocontrast(crop.convert("L"), cutoff=.5).convert("RGB")
        if max(crop.size) < 1400:
            scale = min(2, 1400 / max(crop.size))
            crop = crop.resize((round(crop.width * scale), round(crop.height * scale)), Image.Resampling.LANCZOS)
        views.append(crop)
    uris = []
    for view in views:
        view.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        view.save(buffer, "JPEG", quality=90)
        uris.append("data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"))
    return uris


def apply_reading_patch(raw: dict, patch: ReadingPatch, targets: list[str]) -> dict:
    from .evidence import supported
    from .provider import ProviderError

    names = [item.field for item in patch.readings]
    if len(names) != len(set(names)) or set(names) != set(targets):
        raise ProviderError("Pembacaan ulang tidak mencakup tepat bagian yang diminta server.")
    result = dict(raw)
    result["reading_notes"] = [note for note in raw.get("reading_notes", []) if note["field"] not in targets]
    result["uncertainties"] = [detail for detail in raw.get("uncertainties", [])
                               if not any(re.search(pattern, detail, re.I) for pattern, field in _LEGACY_FIELDS if field in targets)]
    text = patch.transcribed_text
    for item in patch.readings:
        field = item.field
        if item.status == "unclear":
            result["reading_notes"].append({"field": field if field != "image_quality" else "other",
                                            "reason": "unclear_handwriting", "detail": item.detail or "Bagian ini masih kurang jelas"})
            continue
        if field == "image_quality":
            if item.status == "readable" and patch.image_quality:
                result["image_quality"] = patch.image_quality
            continue
        if field == "authorization":
            if item.status == "readable":
                for key in ("has_signature", "has_qr_code", "has_stamp"):
                    if getattr(patch, key) is not None:
                        result[key] = getattr(patch, key)
            continue
        date_field = field in {"issue_date", "rest_start", "rest_end", "rest_days"}
        key = "raw_" + field if date_field else field
        if item.status == "absent":
            # Absence is final for this request; it is not a reason to call the model again.
            result[key] = None
            if date_field:
                result[field] = None
        elif not item.quote or not supported(item.quote, text):
            raise ProviderError("Kutipan pembacaan ulang tidak didukung teks hasil baca. Tidak ada keputusan surat.")
        else:
            result[key] = item.quote
            if date_field:
                result[field] = None  # Calendar normalization remains server-owned.
    result["transcribed_text"] = "\n".join(dict.fromkeys((raw["transcribed_text"], text)))
    if len(result["transcribed_text"]) > 8000:
        raise ProviderError("Teks pembacaan ulang melampaui kapasitas pemeriksaan.")
    return result


def reading_label(field: str) -> str:
    return _LABELS.get(field, "informasi pendukung")
