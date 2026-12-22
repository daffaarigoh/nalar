"""Independent, offline OCR evidence. Qwen remains the document reader.

Use only the already bundled RapidOCR runtime. Never download models or send
images to another service. OCR agreement is reading evidence, not authenticity.
"""
from __future__ import annotations

import base64
import io
import math
import re
import threading
import time
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps

from .config import Settings
from .evidence import parse_date_quote, contextual_date
from .provider import ProviderError

CRITICAL_FIELDS = ("patient_name", "issue_date", "rest_start", "rest_end")

_DATE_SCAN_PATTERNS = (
    re.compile(r"\d{4}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{1,2}"),
    re.compile(r"\d{1,2}\s*[/-]\s*\d{1,2}\s*[/-]\s*\d{4}"),
    re.compile(r"\d{1,2}\s*[A-Za-z]+\.?\s*\d{4}"),
    re.compile(r"[A-Za-z]+\.?\s+\d{1,2},?\s*\d{4}"),
)
_CONFLICT_ANCHORS = {
    "patient_name": re.compile(r"^\s*(?:nama(?:\s*pasien)?|patient(?:\s*name)?|name)\s*[:：]\s*(.{5,})$", re.IGNORECASE),
    "rest_start": re.compile(r"\b(?:mulai|dari|from)\b", re.IGNORECASE),
    "rest_end": re.compile(r"\b(?:sampai|hingga|berakhir|until|to)\b", re.IGNORECASE),
    "issue_date": re.compile(r"\b(?:tanggal\s*terbit|tgl\.?\s*surat|issue\s*date)\b", re.IGNORECASE),
}


def page_image(prepared, page: int) -> Image.Image:
    if not 1 <= page <= len(prepared.images):
        raise ValueError("Invalid page")
    source = getattr(prepared, "source_data", None)
    if source and source.startswith(b"%PDF-"):
        import pypdfium2 as pdfium
        with pdfium.PdfDocument(source) as pdf:
            current = pdf[page - 1]
            try:
                width, height = current.get_size()
                bitmap = current.render(scale=min(4, 2800 / max(width, height)))
                try:
                    return bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                current.close()
    if source and not source.startswith(b"%PDF-"):
        with Image.open(io.BytesIO(source)) as image:
            image.seek(page - 1)
            return ImageOps.exif_transpose(image).convert("RGB")
    with Image.open(io.BytesIO(base64.b64decode(prepared.images[page - 1].split(",", 1)[1], validate=True))) as image:
        return image.convert("RGB")


def normalize(text: str) -> str:
    return re.sub(r"[^\w]+", "", text.casefold(), flags=re.UNICODE)


def name_value(text: str) -> str:
    match = re.match(r"^\s*(?:nama(?:\s*pasien)?|name)\s*[:：]\s*(.*)$", text, re.IGNORECASE)
    value = match[1] if match else text
    value = re.split(r"\b(?:umur|usia|tgl|tanggal|jenis|alamat|nik|nip)\s*[:：]", value, flags=re.IGNORECASE)[0]
    value = re.sub(r"^\s*(?:tn|ny|sdr|bpk|ibu|bapak)\.?\s+", "", value, flags=re.IGNORECASE)
    return normalize(value)


def evidence_crop(data: bytes, finding: dict) -> bytes:
    page, bbox = finding.get("page"), finding.get("bbox")
    if (type(page) is not int or page < 1 or not isinstance(bbox, list) or len(bbox) != 4
            or any(type(v) not in {int, float} or not math.isfinite(v) or not 0 <= v <= 1 for v in bbox)
            or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]):
        raise ValueError("Invalid evidence location")
    if data.startswith(b"%PDF-"):
        import pypdfium2 as pdfium
        with pdfium.PdfDocument(data) as pdf:
            if page > len(pdf):
                raise ValueError("Invalid evidence page")
            source = pdf[page - 1]
            try:
                width, height = source.get_size()
                bitmap = source.render(scale=min(3, 2400 / max(width, height)))
                try:
                    image = bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                source.close()
    else:
        with Image.open(io.BytesIO(data)) as source:
            source.seek(page - 1)
            image = ImageOps.exif_transpose(source).convert("RGB")
    left, top, right, bottom = bbox
    crop = image.crop((max(0, int(left * image.width) - 8), max(0, int(top * image.height) - 8),
                       min(image.width, math.ceil(right * image.width) + 8), min(image.height, math.ceil(bottom * image.height) + 8)))
    crop.thumbnail((1200, 400), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    crop.save(buffer, "PNG")
    return buffer.getvalue()


def date_values(text: str) -> set[str]:
    values = set()
    for pattern in _DATE_SCAN_PATTERNS:
        for match in pattern.finditer(text):
            value = parse_date_quote(match.group())
            if value:
                values.add(value.isoformat())
    return values


def region_quality(rgb: Image.Image, bbox: list[float]) -> dict[str, Any]:
    left, top, right, bottom = bbox
    crop = rgb.crop((max(0, int(left * rgb.width) - 3), max(0, int(top * rgb.height) - 3),
                     min(rgb.width, math.ceil(right * rgb.width) + 3), min(rgb.height, math.ceil(bottom * rgb.height) + 3)))
    gray = np.asarray(crop.convert("L"))
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var()) if gray.size else 0.0
    return {"sharpness": round(sharpness, 3), "text_height_pixels": round((bottom - top) * rgb.height, 1),
            "readable": sharpness >= 1.2 and crop.height >= 8}


class IndependentOCR:
    def __init__(self, settings: Settings, engine=None):
        self.enabled = settings.independent_ocr_enabled
        self.min_confidence = settings.ocr_min_confidence
        if not 0 < self.min_confidence <= 1:
            raise ValueError("Ambang pembacaan OCR harus di atas 0 dan maksimal 1.")
        self._engine = engine
        self._lock = threading.Lock()

    def public(self):
        return {"enabled": self.enabled, "engine": "rapidocr_onnxruntime",
                "min_confidence": self.min_confidence, "mode": "local",
                "scope": "critical_field_reading_not_authentication"}

    def _read(self, image: Image.Image):
        with self._lock:
            if self._engine is None:
                from rapidocr_onnxruntime import RapidOCR
                self._engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
            bgr = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
            rows, _ = self._engine(bgr)
        return rows or []

    def extract(self, prepared, pages: list[int] | None = None) -> dict:
        if not self.enabled:
            return {"enabled": False, "status": "disabled", "entries": [], "images": {}, "elapsed_ms": 0}
        started = time.monotonic()
        entries = []
        images = {}
        try:
            for page in (pages if pages is not None else range(1, len(prepared.images) + 1)):
                rgb = page_image(prepared, page)
                rgb.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
                images[page] = rgb
                for polygon, text, confidence in self._read(rgb):
                    confidence = float(confidence)
                    if not isinstance(text, str) or not math.isfinite(confidence) or confidence < self.min_confidence:
                        continue
                    points = np.asarray(polygon, dtype=float)
                    if points.shape != (4, 2) or not np.isfinite(points).all():
                        continue
                    bbox = [max(0., float(points[:, 0].min()) / rgb.width), max(0., float(points[:, 1].min()) / rgb.height),
                            min(1., float(points[:, 0].max()) / rgb.width), min(1., float(points[:, 1].max()) / rgb.height)]
                    if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
                        continue
                    entries.append({"page": page, "text": text[:600], "confidence": round(confidence, 4), "bbox": bbox})
        except Exception:
            raise ProviderError("OCR lokal gagal diproses. Tidak ada keputusan surat; ini kegagalan proses.") from None
        return {"enabled": True, "status": "completed", "entries": entries, "images": images,
                "elapsed_ms": round((time.monotonic() - started) * 1000)}

    def compare(self, extraction: dict, fields: dict, provenance: dict, pages: list[int]) -> dict:
        if not self.enabled:
            return {"enabled": False, "status": "disabled", "fields": {}}
        started = time.monotonic()
        if extraction.get("status") != "completed":
            raise ProviderError("Ekstraksi OCR lokal belum selesai; tidak ada keputusan surat.")
        entries = [entry for entry in extraction["entries"] if entry["page"] in pages]
        images = extraction["images"]
        findings = {}
        for key in CRITICAL_FIELDS:
            value = fields.get(key)
            source = provenance.get(key, {})
            if not value or source.get("source") == "calculated":
                continue
            if key == "patient_name":
                candidates = [row for row in entries if name_value(str(value)) == name_value(row["text"])]
            else:
                anchors = [parsed for context in source.get("context", [])
                           if (parsed := parse_date_quote(context.get("quote", "")))]
                candidates = [row for row in entries if value in date_values(row["text"])
                              or (source.get("source") == "contextual" and anchors
                                  and (inferred := contextual_date(row["text"], anchors))
                                  and inferred.isoformat() == value)]
            candidates.sort(key=lambda row: row["confidence"], reverse=True)
            if candidates:
                row = dict(candidates[0])
                quality = region_quality(images[row["page"]], row["bbox"])
                findings[key] = {"status": "supported" if quality["readable"] else "unreadable",
                                 **row, "quality": quality}
            else:
                anchor = _CONFLICT_ANCHORS[key]
                conflicting = []
                for entry in entries:
                    if entry["confidence"] < .93:
                        continue
                    match = anchor.search(entry["text"])
                    if not match:
                        continue
                    if key == "patient_name":
                        other = name_value(entry["text"])
                        if len(other) >= 5 and other != name_value(str(value)):
                            conflicting.append(entry)
                    elif date_values(entry["text"]) and value not in date_values(entry["text"]):
                        conflicting.append(entry)
                if conflicting:
                    row = dict(max(conflicting, key=lambda entry: entry["confidence"]))
                    findings[key] = {"status": "conflicting", **row, "quality": region_quality(images[row["page"]], row["bbox"])}
                else:
                    findings[key] = {"status": "unsupported", "detail": "OCR lokal tidak memberikan dukungan tambahan untuk field ini."}
        failed = [key for key, finding in findings.items() if finding["status"] != "supported"]
        blocking = [key for key, finding in findings.items() if finding["status"] in {"conflicting", "unreadable"}]
        return {**self.public(), "status": "completed", "fields": findings, "failed_fields": failed,
                "blocking_fields": blocking,
                "elapsed_ms": extraction["elapsed_ms"] + round((time.monotonic() - started) * 1000),
                "limitation": "Kesamaan OCR dan Qwen bukan jaminan benar; berbeda pembacaan tidak membuktikan pemalsuan."}


    def crosscheck(self, prepared, fields: dict, provenance: dict, pages: list[int]) -> dict:
        return self.compare(self.extract(prepared, pages), fields, provenance, pages)
