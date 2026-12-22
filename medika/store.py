from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, runtime: Path):
        self.runtime = runtime
        self.path = runtime / "records"
        self.path.mkdir(mode=0o700, exist_ok=True)
        self._lock = threading.RLock()
        self._records = {}
        self.unreadable_records = 0
        for file in self.path.glob("MDK-*.json"):
            try:
                record = json.loads(file.read_text(encoding="utf-8"))
                if (not isinstance(record, dict) or record.get("id") != file.stem
                        or record.get("state") not in {"queued", "running", "completed", "failed"}
                        or not record.get("created_at")):
                    raise ValueError("Stored Medika record is invalid")
            except (OSError, ValueError):
                # Preserve the original file for recovery. One damaged record
                # must not prevent access to every other document.
                self.unreadable_records += 1
                continue
            self._records[record["id"]] = record
            if record["state"] in {"queued", "running"}:
                record.update(state="failed", stage="failed", error="Proses terhenti saat server dimulai ulang. Jalankan pengujian baru bila diperlukan.")
                self._save(record)

    def _save(self, record):
        target = self.path / (record["id"] + ".json")
        temporary = self.path / (".pending-" + secrets.token_hex(8))
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.chmod(0o600)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    def create(self, record: dict):
        with self._lock:
            full = {"result": None, "error": None, "model": None, "model_profile": None, "model_label": None,
                    "search_provider": None, "search_provider_label": None,
                    "metrics": None, "ocr_text": None, "label": None, "note": "", "reader": None, **record}
            self._save(full)
            self._records[full["id"]] = full

    def update(self, run_id: str, **values):
        allowed = {"state", "stage", "result", "error", "model", "model_profile", "model_label",
                   "search_provider", "search_provider_label", "metrics", "ocr_text", "label", "note", "reader"}
        if not values or not values.keys() <= allowed:
            raise ValueError("Unknown stored fields")
        with self._lock:
            record = {**self._records[run_id], **values}
            self._save(record)
            self._records[run_id] = record

    def get(self, run_id: str, *, private=False):
        with self._lock:
            row = self._records.get(run_id)
        if row is None:
            return None
        data = dict(row)
        for key in ("result", "metrics"):
            data[key] = json.loads(data[key]) if data[key] else None
        if not private:
            data.pop("storage_name", None)
        return data

    def list(self, owner_id: str | None = None):
        with self._lock:
            rows = sorted((dict(record) for record in self._records.values()), key=lambda record: record["created_at"], reverse=True)
        result = []
        for row in rows:
            if owner_id is not None and row.get("owner_id") != owner_id:
                continue
            data = dict(row)
            for key in ("result", "metrics"):
                data[key] = json.loads(data[key]) if data[key] else None
            data.pop("storage_name", None)
            data.pop("ocr_text", None)
            result.append(data)
        return result

    def delete(self, run_id):
        with self._lock:
            (self.path / (run_id + ".json")).unlink(missing_ok=True)
            self._records.pop(run_id, None)

    def export_summary(self, owner_id: str | None = None):
        """Allowlist metadata, including nested results; never export OCR/identity/free text."""
        rows = []
        for row in self.list(owner_id):
            result = row.get("result") or {}
            rows.append({"id": row["id"], "created_at": row["created_at"], "state": row["state"],
                         "model": row.get("model"), "model_profile": row.get("model_profile"),
                         "search_provider": row.get("search_provider"), "pages": row.get("pages"),
                         "result": {key: result.get(key) for key in
                                    ("passed", "status", "score", "max_score", "threshold", "policy_version",
                                     "prompt_version", "failed_checks", "partial_checks")}})
        return rows

    def _expired_ids(self, days: int, stamp: datetime) -> list[str]:
        if days < 1:
            return []
        cutoff = stamp.timestamp() - days * 86400
        result = []
        for run_id, record in self._records.items():
            if record.get("state") not in {"completed", "failed"}:
                continue
            try:
                created = datetime.fromisoformat(record["created_at"])
                if created.tzinfo is None:
                    continue
                if created.timestamp() < cutoff:
                    result.append(run_id)
            except (ValueError, TypeError, KeyError):
                continue
        return result

    def retention_preview(self, days: int, *, stamp: datetime | None = None):
        with self._lock:
            return {"enabled": days > 0, "days": days,
                    "eligible_records": len(self._expired_ids(days, stamp or datetime.now(timezone.utc)))}

    def purge_expired(self, days: int, *, stamp: datetime | None = None):
        """Explicit admin action using server policy. Active jobs are never deleted."""
        deleted = errors = 0
        uploads = (self.runtime / "uploads").resolve()
        with self._lock:
            for run_id in self._expired_ids(days, stamp or datetime.now(timezone.utc)):
                record = self._records[run_id]
                name = record.get("storage_name")
                if not isinstance(name, str) or Path(name).name != name:
                    errors += 1
                    continue
                source = uploads / name
                if source.resolve().parent != uploads:
                    errors += 1
                    continue
                holding = uploads / (".retiring-" + secrets.token_hex(8))
                moved = False
                try:
                    if source.exists():
                        source.rename(holding)
                        moved = True
                    (self.path / (run_id + ".json")).unlink(missing_ok=True)
                    self._records.pop(run_id)
                    if moved:
                        holding.unlink()
                    deleted += 1
                except OSError:
                    errors += 1
                    if moved and run_id in self._records:
                        holding.rename(source)
        return {"enabled": days > 0, "days": days, "deleted_records": deleted, "errors": errors}

