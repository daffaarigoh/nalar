from __future__ import annotations

import base64
import io
import time
import warnings
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import cv2
import numpy as np
import zxingcpp
from PIL import Image, ImageOps, UnidentifiedImageError

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:
    pass

from .config import Settings

_IMAGE_FORMATS: dict[str, tuple[str, str]] = {
    "JPEG": ("image/jpeg", ".jpg"),
    "PNG": ("image/png", ".png"),
    "WEBP": ("image/webp", ".webp"),
    "BMP": ("image/bmp", ".bmp"),
    "TIFF": ("image/tiff", ".tif"),
    "GIF": ("image/gif", ".gif"),
    "HEIF": ("image/heic", ".heic"),
    "HEIC": ("image/heic", ".heic"),
}
_FORMAT_ERROR = "Gunakan berkas JPG, PNG, WEBP, BMP, TIFF, GIF statis, HEIC, atau PDF."


class DocumentError(ValueError):
    pass


@dataclass
class Document:
    mime: str
    extension: str
    pages: int
    width: int
    height: int


@dataclass
class PreparedDocument:
    images: list[str]
    method: str
    signals: dict[str, Any]
    preprocess_ms: int
    source_data: bytes | None = None


def _quality_signals(image: Image.Image) -> dict[str, Any]:
    work = image.convert("L")
    work.thumbnail((1600, 1600))
    gray = np.asarray(work)
    mean_luma = float(gray.mean())
    p99_luma = float(np.percentile(gray, 99))
    contrast = p99_luma - float(np.percentile(gray, 1))
    # Evaluate the content box so large white margins don't dilute sharpness.
    mask = (gray < 200).astype(np.uint8)
    points = cv2.findNonZero(mask)
    roi = gray
    if points is not None:
        x, y, width, height = cv2.boundingRect(points)
        roi = gray[max(0, y-4):min(gray.shape[0], y+height+4), max(0, x-4):min(gray.shape[1], x+width+4)]
    sharpness = float(cv2.Laplacian(roi, cv2.CV_64F).var()) if roi.size else 0.0
    reasons = []
    if min(work.size) < 240:
        reasons.append("Resolusi gambar terlalu kecil untuk memeriksa teks penting.")
    if sharpness < 1.2:
        reasons.append("Ketajaman gambar sangat rendah; karakter penting tidak cukup dapat dibedakan.")
    if mean_luma < 75 and p99_luma < 100:
        reasons.append("Pencahayaan sangat rendah pada hampir seluruh gambar; noise tidak menjadi bukti keterbacaan.")
    return {"readable": not reasons, "sharpness": round(sharpness, 3),
            "contrast": round(contrast, 2), "mean_luma": round(mean_luma, 2),
            "p99_luma": round(p99_luma, 2), "reasons": reasons,
            "method": "content_box_laplacian_exposure_v2", "threshold_status": "conservative_precheck_not_ocr_confidence"}


def inspect_document(data: bytes, settings: Settings) -> Document:
    if not data or len(data) > settings.max_file_bytes:
        raise DocumentError("Berkas harus terisi dan berukuran maksimal 10 MB.")
    if data.startswith(b"%PDF-"):
        try:
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(data)
            try:
                count = len(pdf)
                if count < 1:
                    raise DocumentError("PDF harus berisi minimal 1 halaman.")
                if settings.max_pages > 0 and count > settings.max_pages:
                    raise DocumentError(f"PDF maksimal berisi {settings.max_pages} halaman.")
                page = pdf[0]
                try:
                    width, height = page.get_size()
                    if width <= 0 or height <= 0 or width * height > settings.max_pixels:
                        raise DocumentError("Ukuran halaman PDF tidak didukung.")
                    return Document("application/pdf", ".pdf", count, round(width), round(height))
                finally:
                    page.close()
            finally:
                pdf.close()
        except DocumentError:
            raise
        except Exception:
            raise DocumentError("PDF rusak, terkunci, atau tidak dapat dibaca.") from None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                fmt = (image.format or "").upper()
                if fmt not in _IMAGE_FORMATS:
                    raise DocumentError(_FORMAT_ERROR)
                width, height = image.size
                if width * height > settings.max_pixels:
                    raise DocumentError("Gambar terlalu besar. Batasnya 30 megapiksel.")
                frames = int(getattr(image, "n_frames", 1) or 1)
                if fmt == "TIFF":
                    if frames < 1:
                        raise DocumentError("TIFF tidak memiliki halaman yang dapat dibaca.")
                    if settings.max_pages > 0 and frames > settings.max_pages:
                        raise DocumentError(f"TIFF maksimal berisi {settings.max_pages} halaman.")
                    for index in range(frames):
                        image.seek(index)
                        frame_width, frame_height = image.size
                        if frame_width < 1 or frame_height < 1 or frame_width * frame_height > settings.max_pixels:
                            raise DocumentError("Ukuran salah satu halaman TIFF melampaui batas gambar.")
                    image.seek(0)
                else:
                    if frames != 1 or getattr(image, "is_animated", False):
                        raise DocumentError("Gunakan gambar satu halaman, bukan gambar animasi.")
                mime, extension = _IMAGE_FORMATS[fmt]
                image.verify()
                return Document(mime, extension, frames if fmt == "TIFF" else 1, width, height)
    except DocumentError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise DocumentError(f"Gambar tidak valid atau rusak. {_FORMAT_ERROR}") from None


def _image_signals(image: Image.Image) -> dict[str, Any]:
    """Compute lightweight blank, orientation, and brightness signals from a PIL image."""
    gray = image.convert("L")
    gray.thumbnail((800, 800))
    arr = np.asarray(gray, dtype=np.uint8)
    if arr.size == 0 or arr.shape[0] <= 0 or arr.shape[1] <= 0:
        return {
            "ink_ratio": 0.0,
            "mean_luma": 0.0,
            "horizontal_energy": 0.0,
            "vertical_energy": 0.0,
            "is_blank": True,
            "right_angle_suspected": False,
            "dark_suspected": True,
        }
    mean_luma = float(arr.mean())
    ink_mask = arr < 220
    ink_count = int(ink_mask.sum())
    ink_ratio = ink_count / arr.size
    is_blank = ink_ratio <= 0.0002
    if ink_count == 0:
        horizontal_energy = 0.0
        vertical_energy = 0.0
    else:
        denominator = float(ink_count * ink_count)
        row_counts = ink_mask.sum(axis=1, dtype=np.float64)
        col_counts = ink_mask.sum(axis=0, dtype=np.float64)
        horizontal_energy = float((row_counts * row_counts).sum()) / denominator
        vertical_energy = float((col_counts * col_counts).sum()) / denominator
    right_angle_suspected = (
        not is_blank
        and vertical_energy > max(horizontal_energy * 1.35, horizontal_energy + 0.001)
    )
    return {
        "ink_ratio": round(ink_ratio, 6),
        "mean_luma": round(mean_luma, 2),
        "horizontal_energy": round(horizontal_energy, 6),
        "vertical_energy": round(vertical_energy, 6),
        "is_blank": is_blank,
        "right_angle_suspected": right_angle_suspected,
        "dark_suspected": mean_luma < 75.0,
    }


def _extract_qr_payloads(detector: Any, mat: np.ndarray) -> list[str]:
    found: list[str] = []
    try:
        ok, decoded_info, _, _ = detector.detectAndDecodeMulti(mat)
        if ok and decoded_info is not None:
            for item in decoded_info:
                if isinstance(item, str) and item.strip():
                    found.append(item.strip())
    except Exception:
        pass
    if not found:
        try:
            text, _, _ = detector.detectAndDecode(mat)
            if isinstance(text, str) and text.strip():
                found.append(text.strip())
        except Exception:
            pass
    return found


def _decode_qr_codes(image: Image.Image) -> list[dict[str, str | None]]:
    """Decode locally using original pixels, then overlapping areas across the page.

    Never fetch payload URLs. Successful decoding establishes readability only.
    Dependency/engine failures propagate as processing errors, never an absent QR.
    """
    gray = np.asarray(image.convert("L"))
    candidates: list[str] = []

    def decode_zxing(mat: np.ndarray) -> list[str]:
        return [code.text for code in zxingcpp.read_barcodes(
            mat, formats=zxingcpp.BarcodeFormat.QRCode, try_rotate=True,
            try_downscale=True, try_invert=True,
        ) if code.valid and code.text.strip()]

    # Preserve small, dense codes before any resizing for the vision model.
    candidates.extend(decode_zxing(gray))
    if not candidates:
        height, width = gray.shape
        # Overlap protects codes close to a crop boundary; all four corners are examined.
        for top, bottom in ((0, int(height * .65)), (int(height * .35), height)):
            for left, right in ((0, int(width * .65)), (int(width * .35), width)):
                roi = gray[top:bottom, left:right]
                if min(roi.shape) < 40:
                    continue
                scale = min(2.0, 1800 / max(roi.shape))
                if scale > 1:
                    roi = cv2.resize(roi, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                roi = cv2.copyMakeBorder(roi, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
                candidates.extend(decode_zxing(roi))
    if not candidates:
        # A second engine can recover different QR patterns; use a bounded full-page image.
        work = image.convert("RGB")
        work.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
        bgr = cv2.cvtColor(np.asarray(work), cv2.COLOR_RGB2BGR)
        detector = cv2.QRCodeDetector()
        candidates.extend(_extract_qr_payloads(detector, bgr))
        if not candidates:
            small_gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            threshold = cv2.adaptiveThreshold(
                small_gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10)
            candidates.extend(_extract_qr_payloads(detector, threshold))

    payloads: list[dict[str, str | None]] = []
    seen: set[str] = set()
    for raw_text in candidates:
        cleaned = raw_text.strip()[:500]
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        domain: str | None = None
        if cleaned.casefold().startswith(("http://", "https://")):
            try:
                host = urlsplit(cleaned).hostname
                domain = host.casefold() if host else None
            except ValueError:
                pass  # Payload remains readable even when it is not a valid URL.
        payloads.append({"text": cleaned, "domain": domain})
    return payloads


class DocumentReader:
    def _prepare_pil(self, image: Image.Image) -> tuple[str, dict[str, Any]]:
        rgb = ImageOps.exif_transpose(image).convert("RGB")
        signals = _image_signals(rgb)
        signals["quality"] = _quality_signals(rgb)
        signals["qr_payloads"] = [] if signals["is_blank"] else _decode_qr_codes(rgb)
        signals["qr_readable"] = {"detected": bool(signals["qr_payloads"]),
                                "method": "zxing_opencv_full_page_v2",
                                "scope": "payload_readable_not_issuer_authentication"}
        rgb.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        rgb.save(buffer, format="JPEG", quality=90)
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return "data:image/jpeg;base64," + encoded, signals

    def read(self, data: bytes, document: Document) -> PreparedDocument:
        started = time.monotonic()
        uris: list[str] = []
        page_signals: list[dict[str, Any]] = []
        if document.mime != "application/pdf":
            with Image.open(io.BytesIO(data)) as image:
                frames = int(getattr(image, "n_frames", 1) or 1) if document.mime == "image/tiff" else 1
                if frames > 1:
                    for index in range(frames):
                        image.seek(index)
                        uri, sig = self._prepare_pil(image.copy())
                        uris.append(uri)
                        page_signals.append(sig)
                    method = "tiff_multipage_vision"
                else:
                    uri, sig = self._prepare_pil(image)
                    uris.append(uri)
                    page_signals.append(sig)
                    method = "image_vision"
        else:
            import pypdfium2 as pdfium

            pdf = pdfium.PdfDocument(data)
            try:
                for index in range(len(pdf)):
                    page = pdf[index]
                    try:
                        width, height = page.get_size()
                        scale = min(2.5, 1800 / max(width, height))
                        bitmap = page.render(scale=scale)
                        try:
                            image = bitmap.to_pil().copy()
                        finally:
                            bitmap.close()
                        try:
                            uri, sig = self._prepare_pil(image)
                            uris.append(uri)
                            page_signals.append(sig)
                        finally:
                            image.close()
                    finally:
                        page.close()
            finally:
                pdf.close()
            method = "pdf_render_vision"

        all_payloads: list[dict[str, str | None]] = []
        seen_texts: set[str] = set()
        for sig in page_signals:
            page_payloads = sig.pop("qr_payloads", [])
            sig["qr_decode"] = {
                "detected": bool(page_payloads),
                "payloads": page_payloads,
                "decoded_text": page_payloads[0]["text"] if page_payloads else None,
                "domain": page_payloads[0]["domain"] if page_payloads else None,
            }
            for item in page_payloads:
                text_val = item.get("text")
                if text_val and text_val not in seen_texts:
                    seen_texts.add(text_val)
                    all_payloads.append(item)
        qr_decode = {
            "detected": bool(all_payloads),
            "payloads": all_payloads,
            "decoded_text": all_payloads[0]["text"] if all_payloads else None,
            "domain": all_payloads[0]["domain"] if all_payloads else None,
        }

        signals = {
            "pages": len(uris),
            "ink_ratio": min(s["ink_ratio"] for s in page_signals) if page_signals else 0.0,
            "ink_ratio_max": max(s["ink_ratio"] for s in page_signals) if page_signals else 0.0,
            "mean_luma": min(s["mean_luma"] for s in page_signals) if page_signals else 0.0,
            "is_blank": all(s["is_blank"] for s in page_signals) if page_signals else True,
            "right_angle_suspected": any(s["right_angle_suspected"] for s in page_signals),
            "dark_suspected": any(s["dark_suspected"] for s in page_signals),
            "qr_decode": qr_decode,
            "qr_readable": {"detected": any(s["qr_readable"]["detected"] for s in page_signals),
                            "method": "zxing_opencv_full_page_v2",
                            "scope": "payload_readable_not_issuer_authentication"},
            "per_page": page_signals,
            "quality": {"readable": any(not s["is_blank"] for s in page_signals) and all(s["quality"]["readable"] for s in page_signals if not s["is_blank"]),
                        "reasons": list(dict.fromkeys(reason for s in page_signals if not s["is_blank"] for reason in s["quality"]["reasons"])),
                        "pages": [s["quality"] for s in page_signals]},
        }
        return PreparedDocument(
            images=uris,
            method=method,
            signals=signals,
            preprocess_ms=round((time.monotonic() - started) * 1000),
            source_data=data,
        )

