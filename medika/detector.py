"""Offline Community Forensics ONNX inference; no runtime downloads or remote code."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import threading
import time
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from .config import Settings
from .provider import ProviderError

MODEL_ID = "OwensLab/commfor-model-384"
MODEL_REVISION = "6076002bf0d9dd37537f965ee2f06f826c333b61"
PREPROCESS_VERSION = "commfor-resize440-center384-imagenet-v1"
INFERENCE_VERSION = "document-full-coverage-native-detail-v2"
AGGREGATION = "max(area_weighted_coverage,native_detail_second_highest)_with_provenance"
PATCH_SIZE = 384
_IMAGENET_MEAN = np.array([.485, .456, .406], dtype=np.float32)
_IMAGENET_STD = np.array([.229, .224, .225], dtype=np.float32)
_GEN_AI_MARKERS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("iptc_trained_algorithmic_media", re.compile(rb"trainedAlgorithmicMedia|compositeWithTrainedAlgorithmicMedia")),
    ("google_generative_ai", re.compile(rb"Created by Google Generative AI|Made with Google AI", re.IGNORECASE)),
    ("synthid_watermark", re.compile(rb"Added imperceptible SynthId watermark", re.IGNORECASE)),
)
_C2PA_VENDOR_MARKER = re.compile(rb"OpenAI|ChatGPT|DALL-?E|Adobe Firefly", re.IGNORECASE)


def _to_tensor(image: Image.Image) -> np.ndarray:
    arr = np.asarray(image, dtype=np.float32) / 255.0
    arr = (arr - _IMAGENET_MEAN) / _IMAGENET_STD
    return np.ascontiguousarray(arr.transpose(2, 0, 1)[None])


def inspect_ai_provenance(source: bytes | None) -> dict[str, Any]:
    """Detect explicit C2PA/IPTC generative AI provenance markers in image bytes."""
    if not source:
        return {"detected": False, "has_c2pa": False, "signals": []}
    has_c2pa = b"c2pa" in source.lower()
    signals = [label for label, pattern in _GEN_AI_MARKERS if pattern.search(source)]
    if has_c2pa and _C2PA_VENDOR_MARKER.search(source):
        signals.append("c2pa_generative_vendor")
    return {"detected": bool(signals), "has_c2pa": has_c2pa, "signals": signals}


def preprocess(image: Image.Image) -> np.ndarray:
    rgb = ImageOps.exif_transpose(image).convert("RGB")
    width, height = rgb.size
    if min(width, height) < 1:
        raise ValueError("Empty image")
    # Match torchvision Resize(shorter edge=440, bilinear) + CenterCrop(384).
    size = (440, int(440 * height / width)) if width <= height else (int(440 * width / height), 440)
    rgb = rgb.resize(size, Image.Resampling.BILINEAR)
    left, top = round((rgb.width - 384) / 2), round((rgb.height - 384) / 2)
    return _to_tensor(rgb.crop((left, top, left + 384, top + 384)))


def view_plan(width: int, height: int) -> list[dict]:
    """Bounded overlapping coverage with a partition of area for aggregation.

    Weights partition the page using midpoints of tile centers. Thus overlapping
    pixels do not create extra votes merely by adding more views. Each axis has
    at most five positions, including both edges, even for very long pages.
    """
    if width < 1 or height < 1:
        raise ValueError("Empty page")
    edge = max(1, round(max(min(width, height) * .75, max(width, height) / 4)))
    tile_w, tile_h = min(width, edge), min(height, edge)

    def axis(size, length):
        count = math.ceil((size - length) / max(1, length * .75)) + 1
        positions = sorted({round(index * (size - length) / max(1, count - 1)) for index in range(count)})
        centers = [value + length / 2 for value in positions]
        bounds = [0.] + [(a + b) / 2 for a, b in zip(centers, centers[1:])] + [float(size)]
        return [(position, (bounds[index + 1] - bounds[index]) / size) for index, position in enumerate(positions)]

    views = []
    for y, wy in axis(height, tile_h):
        for x, wx in axis(width, tile_w):
            views.append({"id": f"region-{len(views) + 1}", "role": "coverage",
                          "bbox": [x / width, y / height, (x + tile_w) / width, (y + tile_h) / height],
                          "weight": wx * wy})
    if len(views) > 1:
        views.insert(0, {"id": "overview", "role": "overview", "bbox": [0., 0., 1., 1.], "weight": 0.})
    return views


def preprocess_region(image: Image.Image, bbox: list[float]) -> np.ndarray:
    """Keep every pixel in a region: fit with white padding, never center-crop."""
    left, top, right, bottom = bbox
    crop = image.crop((round(left * image.width), round(top * image.height),
                       round(right * image.width), round(bottom * image.height)))
    fitted = ImageOps.pad(crop, (PATCH_SIZE, PATCH_SIZE), method=Image.Resampling.BILINEAR, color="white")
    return _to_tensor(fitted)


def native_detail_plan(width: int, height: int) -> list[dict]:
    """Sample 1:1 384x384 patches without downscaling when coverage tiles shrink details >1.5x."""
    if min(width, height) < 512:
        return []
    edge = max(1, round(max(min(width, height) * .75, max(width, height) / 4)))
    if max(min(width, edge), min(height, edge)) <= 576:
        return []
    xs = [max(0, min(width - PATCH_SIZE, round(width * frac - PATCH_SIZE / 2))) for frac in (0.25, 0.5, 0.75)]
    ys = [max(0, min(height - PATCH_SIZE, round(height * frac - PATCH_SIZE / 2))) for frac in (0.25, 0.5, 0.75)]
    views = []
    for y in ys:
        for x in xs:
            views.append({
                "id": f"detail-{len(views) + 1}",
                "role": "native_detail",
                "bbox": [x / width, y / height, (x + PATCH_SIZE) / width, (y + PATCH_SIZE) / height],
                "crop": (x, y, x + PATCH_SIZE, y + PATCH_SIZE),
            })
    return views


def preprocess_native_crop(image: Image.Image, crop: tuple[int, int, int, int]) -> np.ndarray:
    """Extract an exact 384x384 1:1 patch with zero resampling."""
    patch = image.crop(crop)
    if patch.size != (PATCH_SIZE, PATCH_SIZE):
        patch = ImageOps.pad(patch, (PATCH_SIZE, PATCH_SIZE), method=Image.Resampling.BILINEAR, color="white")
    return _to_tensor(patch)


def probability(logit: float) -> float:
    if not math.isfinite(logit):
        raise ValueError("Non-finite detector output")
    return 1 / (1 + math.exp(-max(-60, min(60, logit))))


class LocalAIDetector:
    def __init__(self, settings: Settings):
        self.enabled = settings.ai_detection_enabled
        self.threshold = settings.ai_threshold
        if not 0 < self.threshold <= 1 or not math.isfinite(self.threshold):
            raise ValueError("Ambang detektor AI harus berada di atas 0 dan maksimal 1.")
        self.path = settings.ai_model_path or settings.runtime / "models" / "community_forensics.onnx"
        self.threads = settings.ai_threads
        self._session: Any = None
        self._lock = threading.Lock()
        self._digest: str | None = None

    def public(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "model": MODEL_ID, "revision": MODEL_REVISION,
                "available": self.path.is_file() and self.path.with_suffix(".json").is_file(),
                "threshold": self.threshold, "threshold_status": "provisional_not_document_calibrated",
                "mode": "local_onnx", "preprocess_version": PREPROCESS_VERSION,
                "inference_version": INFERENCE_VERSION, "aggregation": AGGREGATION,
                "coverage": "full_page_overlapping_regions", "localization": "inspection_regions_only"}

    def _load(self):
        with self._lock:
            if self._session is not None:
                return self._session
            try:
                import onnxruntime as ort
                manifest = json.loads(self.path.with_suffix(".json").read_text())
                digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
                if (manifest.get("sha256") != digest or manifest.get("model") != MODEL_ID
                        or manifest.get("revision") != MODEL_REVISION
                        or manifest.get("preprocess_version") != PREPROCESS_VERSION):
                    raise ValueError("Detector manifest mismatch")
                options = ort.SessionOptions()
                options.intra_op_num_threads = self.threads
                options.inter_op_num_threads = 1
                session = ort.InferenceSession(str(self.path), sess_options=options, providers=["CPUExecutionProvider"])
                self._session, self._digest = session, digest
                return session
            except Exception:
                raise ProviderError("Detektor AI lokal belum siap atau integritas model tidak sesuai. Jalankan pemasangan detektor di server; pemeriksaan surat tidak diluluskan otomatis.") from None

    def analyze(self, prepared) -> dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "status": "disabled"}
        started = time.monotonic()
        session = self._load()
        pages: list[dict] = []

        def inspect_page(image, index):
            image = ImageOps.exif_transpose(image).convert("RGB")
            input_name = session.get_inputs()[0].name
            regions = []
            weighted_logit = 0.
            for view in view_plan(*image.size):
                output = session.run(None, {input_name: preprocess_region(image, view["bbox"])})[0]
                logit = float(np.asarray(output).reshape(-1)[0])
                score = probability(logit)
                weighted_logit += view["weight"] * logit
                regions.append({**view, "score": score})
            coverage_score = probability(weighted_logit)
            detail_scores: list[float] = []
            for view in native_detail_plan(*image.size):
                output = session.run(None, {input_name: preprocess_native_crop(image, view["crop"])})[0]
                score = probability(float(np.asarray(output).reshape(-1)[0]))
                detail_scores.append(score)
                regions.append({"id": view["id"], "role": view["role"], "bbox": view["bbox"], "weight": 0.0, "score": score})
            native_detail_score = (sorted(detail_scores)[-2] if len(detail_scores) >= 2 else detail_scores[0]) if detail_scores else None
            page_score = max(coverage_score, native_detail_score) if native_detail_score is not None else coverage_score
            return {"page": index + 1, "score": page_score, "coverage_score": coverage_score,
                    "native_detail_score": native_detail_score, "coverage_fraction": 1.,
                    "region_count": len(regions), "detail_region_count": len(detail_scores), "regions": regions,
                    "peak_region_score": max(region["score"] for region in regions),
                    "overview_score": regions[0]["score"]}
        try:
            source = getattr(prepared, "source_data", None)
            if source and not source.startswith(b"%PDF-"):
                # Use the uploaded pixels, before the vision pipeline's JPEG re-encoding.
                with Image.open(io.BytesIO(source)) as image:
                    for index in range(len(prepared.images)):
                        image.seek(index)
                        pages.append(inspect_page(image, index))
            else:
                for index, uri in enumerate(prepared.images):
                    with Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1], validate=True))) as image:
                        pages.append(inspect_page(image, index))
            if not pages:
                raise ValueError("No pages")
        except Exception:
            raise ProviderError("Detektor AI lokal gagal memproses gambar. Ini kegagalan proses, bukan keputusan surat.") from None
        scores = [page["score"] for page in pages]
        provenance = inspect_ai_provenance(source)
        detail_page_scores = [page["native_detail_score"] for page in pages if page.get("native_detail_score") is not None]
        return {**self.public(), "status": "completed", "score": max(scores), "page_scores": scores, "pages": pages,
                "native_detail_max_score": max(detail_page_scores) if detail_page_scores else None,
                "ai_provenance": provenance,
                "trigger_pages": [page["page"] for page in pages if page["score"] >= self.threshold],
                "highest_score_page": max(pages, key=lambda page: page["score"])["page"],
                "sha256": self._digest, "elapsed_ms": round((time.monotonic() - started) * 1000),
                "input": "original_pixels" if source and not source.startswith(b"%PDF-") else "rendered_pdf",
                "localization_available": False,
                "limitation": "Skor menunjukkan pola gambar, bukan bukti lokasi edit atau kepastian keaslian. Area adalah cakupan pemeriksaan. Render Python tidak membuktikan penggunaan generator gambar AI; edit kecil/generator baru dapat terlewat. Ambang untuk metode cakupan ini belum dikalibrasi pada surat berlabel AI yang terverifikasi."}
