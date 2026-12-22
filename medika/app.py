from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal

from .analysis import POLICY_VERSION
from .config import ROOT, Settings
from .directory import EntityDirectory
from .documents import DocumentError, DocumentReader, inspect_document
from .detector import LocalAIDetector
from .ocr import IndependentOCR, evidence_crop, CRITICAL_FIELDS
from .helpdesk import Helpdesk, Ticket
from .identity import IdentityVerifier
from .provider import ProviderError, ProviderRegistry
from .store import Store, now
from .verifier import evaluate_prepared_document

logger = logging.getLogger("medika")


class Review(BaseModel):
    label: Literal["pass", "fail", "needs_review"] | None
    note: str = Field(default="", max_length=1000)


class RetentionCleanup(BaseModel):
    confirm: Literal[True]


def create_app(settings: Settings | None = None, provider=None, reader=None, directory=None, detector=None, ocr=None, providers: ProviderRegistry | None = None):
    settings = settings or Settings.load()
    identities = IdentityVerifier(settings)
    settings.prepare()
    store = Store(settings.runtime)
    registry = providers or ProviderRegistry.from_settings(settings, primary=provider)
    primary = registry.get(None)
    reader = reader or DocumentReader()
    directory = directory or EntityDirectory(settings)
    detector = detector or LocalAIDetector(settings)
    ocr = ocr or IndependentOCR(settings)
    pool = ThreadPoolExecutor(max_workers=settings.max_workers, thread_name_prefix="medika-worker")
    pending = threading.BoundedSemaphore(settings.max_queue)
    check_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            pool.shutdown(wait=False)
            for resource in (registry, directory):
                closer = getattr(resource, "close", None)
                if callable(closer):
                    try:
                        closer()
                    except Exception:
                        pass

    app = FastAPI(title="Medika", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.store, app.state.provider, app.state.providers, app.state.settings = store, primary, registry, settings

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        # Loopback by default. For an explicitly exposed server, the token lives only
        # in the server environment and is required on every page and API request.
        host = request.headers.get("host", "").split(":", 1)[0].lower()
        trusted_hosts = {"localhost", "127.0.0.1", "testserver", *settings.allowed_hosts}
        if not settings.require_token and host not in trusted_hosts:
            return JSONResponse({"detail": "Medika hanya dapat diakses melalui koneksi lokal."}, status_code=403)
        if settings.require_token:
            supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(supplied, settings.require_token):
                return Response("Akses Medika memerlukan autentikasi server.", status_code=401, headers={"WWW-Authenticate": "Bearer"})
        try:
            request.state.principal = identities.resolve(request.headers.get("x-rehat-identity"))
        except ValueError:
            return JSONResponse({"detail": "Identitas pengguna dari server tidak valid atau kedaluwarsa."}, status_code=401)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Permintaan lintas situs ditolak."}, status_code=403)
            if request.headers.get("x-medika-request") != "dashboard":
                return JSONResponse({"detail": "Header permintaan Medika diperlukan."}, status_code=403)
            try:
                length = int(request.headers.get("content-length", "0"))
            except ValueError:
                return JSONResponse({"detail": "Ukuran permintaan tidak valid."}, status_code=400)
            if length > settings.max_file_bytes + 128 * 1024:
                return JSONResponse({"detail": "Berkas maksimal 10 MB."}, status_code=413)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "SAMEORIGIN",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; frame-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'",
        })
        return response

    @app.get("/")
    def home():
        return FileResponse(ROOT / "static/index.html")

    helpdesk = Helpdesk(settings.decision_url)

    @app.get("/evaluation")
    def evaluation_page():
        return FileResponse(ROOT / "static/evaluation.html")

    @app.get("/helpdesk")
    def helpdesk_page():
        return FileResponse(ROOT / "static/helpdesk.html")

    @app.post("/api/helpdesk/classify")
    def classify_ticket(ticket: Ticket):
        return helpdesk.classify(ticket)

    @app.get("/api/health")
    def health():
        search_providers = directory.list_public_providers(check_live=False) if hasattr(directory, "list_public_providers") else []
        default_search = getattr(directory, "default_provider", "google_places")
        return {"name": "Medika", "provider": primary.public(), "models": registry.list_public(),
                "default_model": registry.default_profile, "policy_version": POLICY_VERSION,
                "directory": directory.status(),
                "search_providers": search_providers,
                "default_search_provider": default_search,
                "ai_detector": detector.public(),
                "independent_ocr": ocr.public(),
                "storage_health": {"unreadable_records": store.unreadable_records},
                "identity_mode": settings.identity_mode,
                "concurrency": {"max_workers": settings.max_workers, "max_queue": settings.max_queue},
                "retention": {"enabled": settings.retention_days > 0, "days": settings.retention_days},
                "max_file_mb": 10, "max_pages": settings.max_pages or None, "storage": "server_private", "authenticity": "not_verified"}

    @app.post("/api/provider/check")
    def provider_check():
        if not check_lock.acquire(blocking=False):
            raise HTTPException(409, "Pemeriksaan koneksi sedang berjalan.")
        try:
            status = dict(registry.check_all())
            if hasattr(directory, "list_public_providers"):
                status["search_providers"] = directory.list_public_providers(check_live=True)
                status["default_search_provider"] = getattr(directory, "default_provider", "google_places")
            detector_status = detector.public()
            status["ai_detector"] = detector_status
            if detector_status.get("enabled") and not detector_status.get("available"):
                status["ready"] = False
                status["message"] = "Detektor AI lokal belum tersedia di server."
            return status
        finally:
            check_lock.release()

    @app.get("/api/runs")
    def runs(request: Request):
        return {"runs": store.list(request.state.principal.scope)}

    def execute(run_id: str, path: Path, document, active_provider, enqueued_at: float, selected_search: str | None = None):
        started = time.monotonic()
        try:
            store.update(run_id, state="running", stage="reading")
            prepared = reader.read(path.read_bytes(), document)
            result, metrics = evaluate_prepared_document(
                prepared,
                active_provider,
                directory,
                on_analyzing=lambda: store.update(run_id, stage="analyzing", reader=prepared.method),
                on_checking=lambda: store.update(run_id, stage="checking", model=active_provider.model),
                detector=detector,
                ocr=ocr,
                search_provider=selected_search,
            )
            transcribed = result["fields"].get("transcribed_text", "")
            metrics["total_ms"] = round((time.monotonic() - started) * 1000)
            metrics["queue_wait_ms"] = max(0, round((started - enqueued_at) * 1000))
            metrics["total_with_queue_ms"] = metrics["total_ms"] + metrics["queue_wait_ms"]
            store.update(
                run_id,
                state="completed",
                stage="completed",
                reader=prepared.method,
                ocr_text=transcribed,
                result=json.dumps(result, ensure_ascii=False),
                metrics=json.dumps(metrics),
            )
        except (ProviderError, DocumentError) as exc:
            logger.warning("run_failed run_id=%s error_type=%s", run_id, type(exc).__name__)
            store.update(run_id, state="failed", stage="failed", error=str(exc), model=active_provider.model or None)
        except Exception as exc:
            # Never return or log raw upstream bodies, URLs, credentials, OCR text or tracebacks.
            logger.warning("run_unexpected_error run_id=%s error_type=%s", run_id, type(exc).__name__)
            store.update(run_id, state="failed", stage="failed", error="Proses pembacaan belum berhasil. Berkas atau layanan belum dapat diproses; ini bukan keputusan tentang surat.")
        finally:
            pending.release()

    @app.post("/api/runs", status_code=202)
    async def upload(request: Request, file: UploadFile = File(...), model: str = Form("qwen-38"), search_provider: str | None = Form(None)):
        selected_profile = (model or registry.default_profile).strip()
        if not registry.has(selected_profile):
            raise HTTPException(422, "Pilihan model tidak dikenal oleh server.")
        if not registry.is_configured(selected_profile):
            raise HTTPException(503, "Model yang dipilih belum dikonfigurasi di server.")
        has_search_profiles = hasattr(directory, "has_provider")
        default_search = getattr(directory, "default_provider", "google_places")
        selected_search = (search_provider or default_search).strip().casefold()
        if has_search_profiles:
            if not directory.has_provider(selected_search):
                raise HTTPException(422, "Pilihan layanan pencarian fasilitas tidak dikenal oleh server.")
            if search_provider is not None and selected_search == "web_search" and not directory.is_provider_configured(selected_search):
                raise HTTPException(503, "Layanan pencarian fasilitas yang dipilih belum dikonfigurasi di server.")
        selected_provider = registry.get(selected_profile)
        data = await file.read(settings.max_file_bytes + 1)
        await file.close()
        try:
            document = inspect_document(data, settings)
        except DocumentError as exc:
            raise HTTPException(422, str(exc)) from None
        if not pending.acquire(blocking=False):
            raise HTTPException(429, "Antrean baseline penuh. Tunggu satu pengujian selesai.")
        run_id = "MDK-" + secrets.token_hex(6).upper()
        name = Path((file.filename or "dokumen").replace("\\", "/")).name
        name = "".join(char for char in name if ord(char) >= 32)[:160] or "dokumen"
        storage_name = run_id + document.extension
        path = settings.runtime / "uploads" / storage_name
        search_label = directory.provider_label(selected_search) if hasattr(directory, "provider_label") else selected_search
        try:
            path.write_bytes(data)
            path.chmod(0o600)
            store.create({"id": run_id, "filename": name, "mime": document.mime, "size": len(data),
                          "owner_id": request.state.principal.owner_id,
                          "model_profile": selected_profile, "model_label": registry.label(selected_profile),
                          "search_provider": selected_search, "search_provider_label": search_label,
                          "pages": document.pages, "created_at": now(), "state": "queued", "stage": "queued", "storage_name": storage_name})
            # Omitted selection follows the server's default and fallback policy.
            # An explicit provider remains isolated for single-provider comparisons.
            lookup_override = selected_search if has_search_profiles and search_provider is not None else None
            pool.submit(execute, run_id, path, document, selected_provider, time.monotonic(), lookup_override)
        except Exception:
            pending.release()
            path.unlink(missing_ok=True)
            raise
        return {"id": run_id}

    def get_run(run_id: str, request: Request, private=False):
        record = store.get(run_id, private=private)
        scope = request.state.principal.scope
        if not record or (scope is not None and record.get("owner_id") != scope):
            raise HTTPException(404, "Pengujian tidak ditemukan.")
        return record

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str, request: Request):
        return get_run(run_id, request)

    @app.get("/api/runs/{run_id}/file")
    def run_file(run_id: str, request: Request):
        run = get_run(run_id, request, private=True)
        return FileResponse(settings.runtime / "uploads" / run["storage_name"], media_type=run["mime"], filename=run["filename"], content_disposition_type="inline")

    @app.put("/api/runs/{run_id}/review")
    def review(run_id: str, body: Review, request: Request):
        run = get_run(run_id, request)
        if run["state"] != "completed":
            raise HTTPException(409, "Label penilai hanya dapat dicatat setelah pengujian selesai.")
        store.update(run_id, label=body.label, note=body.note.strip())
        return get_run(run_id, request)

    @app.get("/api/runs/{run_id}/evidence/{field}")
    def run_evidence(run_id: str, field: str, request: Request):
        run = get_run(run_id, request, private=True)
        finding = ((run.get("result") or {}).get("evidence", {}).get(field) or {}).get("ocr")
        if field not in CRITICAL_FIELDS or not finding or not finding.get("bbox"):
            raise HTTPException(404, "Area bukti pembacaan tidak tersedia.")
        try:
            data = (settings.runtime / "uploads" / run["storage_name"]).read_bytes()
            crop = evidence_crop(data, finding)
        except Exception:
            raise HTTPException(422, "Area bukti tidak dapat ditampilkan.") from None
        return Response(crop, media_type="image/png")

    @app.get("/api/runs/{run_id}/ai-regions/{page}/{region_id}")
    def ai_region(run_id: str, page: int, region_id: str, request: Request):
        run = get_run(run_id, request, private=True)
        ai = ((run.get("result") or {}).get("verification_signals") or {}).get("ai_detection") or {}
        page_result = next((item for item in ai.get("pages", []) if item.get("page") == page), {})
        region = next((item for item in page_result.get("regions", []) if item.get("id") == region_id), None)
        if not region:
            raise HTTPException(404, "Area pemeriksaan AI tidak tersedia.")
        try:
            crop = evidence_crop((settings.runtime / "uploads" / run["storage_name"]).read_bytes(),
                                 {"page": page, "bbox": region.get("bbox")})
        except Exception:
            raise HTTPException(422, "Area pemeriksaan tidak dapat ditampilkan.") from None
        return Response(crop, media_type="image/png")

    @app.delete("/api/runs/{run_id}")
    def delete(run_id: str, request: Request):
        run = get_run(run_id, request, private=True)
        if run["state"] in {"queued", "running"}:
            raise HTTPException(409, "Tunggu pengujian selesai sebelum menghapusnya.")
        (settings.runtime / "uploads" / run["storage_name"]).unlink(missing_ok=True)
        store.delete(run_id)
        return {"deleted": True}

    @app.get("/api/export")
    def export(request: Request):
        # Explicit download; no raw uploads or OCR bodies are included.
        payload = {"project": "Medika", "exported_at": now(), "policy_version": POLICY_VERSION,
                    "authenticity": "not_verified", "runs": store.export_summary(request.state.principal.scope)}
        return Response(json.dumps(payload, ensure_ascii=False, indent=2), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="medika-baseline.json"'})

    @app.get("/api/retention")
    def retention(request: Request):
        if request.state.principal.role != "admin":
            raise HTTPException(403, "Kebijakan retensi hanya dapat diperiksa administrator.")
        return store.retention_preview(settings.retention_days)

    @app.post("/api/retention/cleanup")
    def retention_cleanup(body: RetentionCleanup, request: Request):
        if request.state.principal.role != "admin":
            raise HTTPException(403, "Pembersihan retensi memerlukan administrator.")
        if settings.retention_days < 1:
            raise HTTPException(409, "Kebijakan retensi belum diaktifkan di server.")
        return store.purge_expired(settings.retention_days)

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app

