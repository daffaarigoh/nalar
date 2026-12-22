"""Standalone benchmark comparing Google Places vs internal Web Search on public/synthetic facility cases."""
from __future__ import annotations

import argparse
import math
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from medika.config import Settings
from medika.directory import EntityDirectory, PlacesQuotaGuard


BENCHMARK_CASES: tuple[dict[str, str], ...] = (
    # 1. Major hospitals / RSUD (4)
    {"id": "rs-1", "group": "rs_besar", "facility_name": "RSUPN Dr. Cipto Mangunkusumo", "city": "Jakarta Pusat", "expected": "match"},
    {"id": "rs-2", "group": "rs_besar", "facility_name": "RSUD Pasar Minggu", "city": "Jakarta Selatan", "expected": "match"},
    {"id": "rs-3", "group": "rs_besar", "facility_name": "RS Pondok Indah", "city": "Jakarta Selatan", "expected": "match"},
    {"id": "rs-4", "group": "rs_besar", "facility_name": "RSUP Dr. Hasan Sadikin", "city": "Bandung", "expected": "match"},
    # 2. Clinics / Puskesmas / regional hospitals (4)
    {"id": "kl-1", "group": "klinik_puskesmas", "facility_name": "Puskesmas Kecamatan Tebet", "city": "Jakarta Selatan", "expected": "match"},
    {"id": "kl-2", "group": "klinik_puskesmas", "facility_name": "Puskesmas Kecamatan Menteng", "city": "Jakarta Pusat", "expected": "match"},
    {"id": "kl-3", "group": "klinik_puskesmas", "facility_name": "RSUD Kota Tangerang Selatan", "city": "Tangerang Selatan", "expected": "match"},
    {"id": "kl-4", "group": "klinik_puskesmas", "facility_name": "RS Hermina Depok", "city": "Depok", "expected": "match"},
    # 3. Abbreviations & naming variants (3)
    {"id": "var-1", "group": "variasi_singkatan", "facility_name": "RSUD Tarakan", "city": "Jakpus", "expected": "match"},
    {"id": "var-2", "group": "variasi_singkatan", "facility_name": "RSUD Dr. Soetomo", "city": "Sby", "expected": "match"},
    {"id": "var-3", "group": "variasi_singkatan", "facility_name": "RSU Bunda Jakarta", "city": "Jakarta Pusat", "expected": "match"},
    # 4. Wrong-city conflicts (3) - must NOT return matched_live
    {"id": "city-1", "group": "konflik_kota", "facility_name": "RSUD Pasar Minggu", "city": "Surabaya", "expected": "conflict"},
    {"id": "city-2", "group": "konflik_kota", "facility_name": "RSUP Dr. Hasan Sadikin", "city": "Medan", "expected": "conflict"},
    {"id": "city-3", "group": "konflik_kota", "facility_name": "RSUPN Dr. Cipto Mangunkusumo", "city": "Bandung", "expected": "conflict"},
    # 5. Negative cases: fictional facilities + non-healthcare (5) - must NOT match
    {"id": "neg-1", "group": "negatif_fiktif", "facility_name": "Klinik Harapan Bunda Sejati Fiktif", "city": "Jakarta Selatan", "expected": "reject"},
    {"id": "neg-2", "group": "negatif_fiktif", "facility_name": "RS Umum Nusantara Bahagia Rekaan", "city": "Depok", "expected": "reject"},
    {"id": "neg-3", "group": "negatif_fiktif", "facility_name": "Puskesmas Pelita Medika Xyz", "city": "Bandung", "expected": "reject"},
    {"id": "neg-4", "group": "negatif_non_faskes", "facility_name": "Apotek K-24 Tebet", "city": "Jakarta Selatan", "expected": "reject"},
    {"id": "neg-5", "group": "negatif_non_faskes", "facility_name": "Kantin Sehat Nusantara", "city": "Jakarta Pusat", "expected": "reject"},
)

DOCTOR_EXPLORATION_CASES: tuple[dict[str, str], ...] = (
    {"id": "doc-1", "query": "dr. Terawan Agus Putranto RSPAD Gatot Soebroto"},
    {"id": "doc-2", "query": "Prof. dr. Ari Fahrial Syam RSCM Jakarta"},
    {"id": "doc-3", "query": "dr. Fiktif Rekaan Tidak Ada Klinik Xyz"},
)


def _fetch_web_stats(base_url: str) -> dict[str, Any] | None:
    if not base_url:
        return None
    try:
        with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False) as client:
            resp = client.get(f"{base_url.rstrip('/')}/stats")
            if resp.is_success:
                data = resp.json()
                return data if isinstance(data, dict) else None
    except Exception:
        return None
    return None


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * pct) - 1))
    return ordered[idx]


def _classify_outcome(expected: str, status: str) -> bool:
    if expected == "match":
        return status in {"matched_live", "matched_region"}
    if expected == "conflict":
        return status in {"reference_conflict", "city_mismatch", "unverified", "not_found"}
    if expected == "reject":
        return status in {"unverified", "not_found"}
    return False


def _summarize_provider(rows: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [r["elapsed_ms"] for r in rows]
    pos = [r for r in rows if r["expected"] == "match"]
    neg = [r for r in rows if r["expected"] == "reject"]
    conf = [r for r in rows if r["expected"] == "conflict"]
    pos_hit = sum(1 for r in pos if r["status"] == "matched_live")
    pos_region_or_live = sum(1 for r in pos if r["status"] in {"matched_live", "matched_region"})
    neg_fp = sum(1 for r in neg if r["status"] in {"matched_live", "matched_region", "matched_name_only", "reference_conflict"})
    conf_ok = sum(1 for r in conf if r["status"] in {"reference_conflict", "city_mismatch"})
    conf_safe = sum(1 for r in conf if r["status"] != "matched_live")
    errors = sum(1 for r in rows if r["status"] in {"lookup_error", "quota_exceeded"})
    return {
        "total": len(rows),
        "pos_total": len(pos),
        "pos_live": pos_hit,
        "pos_any_geo": pos_region_or_live,
        "neg_total": len(neg),
        "neg_rejected": len(neg) - neg_fp,
        "neg_false_positive": neg_fp,
        "conf_total": len(conf),
        "conf_exact": conf_ok,
        "conf_not_live": conf_safe,
        "errors": errors,
        "avg_ms": round(sum(latencies) / len(latencies)) if latencies else 0,
        "p95_ms": _percentile(latencies, 0.95),
    }


def run_benchmark(
    *,
    web_search_url: str | None = None,
    provider_mode: str = "both",
    delay: float = 0.5,
    include_doctors: bool = False,
) -> tuple[str, dict[str, Any]]:
    base_settings = Settings.load()
    if web_search_url is not None:
        base_settings = replace(base_settings, web_search_base_url=web_search_url.strip().rstrip("/"))

    with tempfile.TemporaryDirectory(prefix="medika-bench-") as tmp:
        runtime_dir = Path(tmp)
        bench_settings = replace(
            base_settings,
            runtime=runtime_dir,
            live_directory=True,
            directory_scope="indonesia",
        )
        # Benchmark shares real Google caps; temporary results must not reset billing counters.
        directory = EntityDirectory(bench_settings, quota=PlacesQuotaGuard(base_settings.runtime))
        try:
            requested = ["google_places", "web_search"] if provider_mode == "both" else [provider_mode]
            active_providers = [p for p in requested if directory.is_provider_configured(p)]
            skipped_providers = [p for p in requested if p not in active_providers]

            stats_before = _fetch_web_stats(bench_settings.web_search_base_url) if "web_search" in active_providers else None
            results_by_provider: dict[str, list[dict[str, Any]]] = {p: [] for p in active_providers}

            for prov in active_providers:
                for idx, case in enumerate(BENCHMARK_CASES):
                    if prov == "web_search" and idx > 0 and delay > 0:
                        time.sleep(delay)
                    raw_fields = {
                        "facility_name": case["facility_name"],
                        "facility_city": case["city"],
                        "issue_city": case["city"],
                    }
                    started = time.monotonic()
                    res = directory.verify(raw_fields, provider=prov)
                    elapsed_ms = round((time.monotonic() - started) * 1000)
                    rec = res.get("matched_record") or {}
                    attempt = (res.get("lookup_attempts") or [{}])[0]
                    results_by_provider[prov].append({
                        "id": case["id"],
                        "group": case["group"],
                        "facility_name": case["facility_name"],
                        "query_city": case["city"],
                        "expected": case["expected"],
                        "status": res["facility_status"],
                        "ok": _classify_outcome(case["expected"], res["facility_status"]),
                        "matched_name": rec.get("official_name") or "-",
                        "matched_city": rec.get("city") or "-",
                        "confidence": rec.get("match_confidence"),
                        "attempt_status": attempt.get("status", "-"),
                        "elapsed_ms": elapsed_ms,
                    })

            stats_after = _fetch_web_stats(bench_settings.web_search_base_url) if "web_search" in active_providers else None

            doctor_rows: list[dict[str, Any]] = []
            if include_doctors and "web_search" in active_providers:
                with httpx.Client(timeout=bench_settings.web_search_timeout, follow_redirects=False, trust_env=False) as client:
                    for doc_case in DOCTOR_EXPLORATION_CASES:
                        if delay > 0:
                            time.sleep(delay)
                        started = time.monotonic()
                        try:
                            resp = client.get(
                                f"{bench_settings.web_search_base_url}/search",
                                params={"q": doc_case["query"], "count": 3, "lang": "id"},
                            )
                            elapsed_ms = round((time.monotonic() - started) * 1000)
                            payload = resp.json() if resp.is_success else {}
                            items = payload.get("results") if isinstance(payload, dict) else []
                            top_title = items[0].get("title", "-") if items else "-"
                            doctor_rows.append({
                                "id": doc_case["id"],
                                "query": doc_case["query"],
                                "count": len(items) if isinstance(items, list) else 0,
                                "top_title": top_title,
                                "elapsed_ms": elapsed_ms,
                            })
                        except Exception as exc:
                            doctor_rows.append({
                                "id": doc_case["id"],
                                "query": doc_case["query"],
                                "count": 0,
                                "top_title": f"ERROR ({type(exc).__name__})",
                                "elapsed_ms": round((time.monotonic() - started) * 1000),
                            })
        finally:
            directory.close()

    lines: list[str] = ["# Perbandingan Pencarian Fasilitas Medika", ""]
    lines.append(f"- Jumlah kasus uji (publik & sintetis): **{len(BENCHMARK_CASES)}**")
    lines.append(f"- Provider aktif: **{', '.join(active_providers) if active_providers else 'tidak ada'}**")
    if skipped_providers:
        lines.append(f"- Provider dilewati (belum dikonfigurasi): `{', '.join(skipped_providers)}`")
    lines.append("")

    summaries = {p: _summarize_provider(rows) for p, rows in results_by_provider.items()}
    if summaries:
        lines.append("## Ringkasan Metrik")
        lines.append("")
        lines.append("| Provider | Faskes Asli Cocok (`matched_live`) | Faskes Asli (Live/Wilayah) | Kasus Negatif Ditolak | False Positive | Konflik Kota Terdeteksi | Error/Kuota | Avg (ms) | P95 (ms) |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for prov, s in summaries.items():
            lines.append(
                f"| `{prov}` | {s['pos_live']}/{s['pos_total']} | {s['pos_any_geo']}/{s['pos_total']} | "
                f"{s['neg_rejected']}/{s['neg_total']} | {s['neg_false_positive']} | "
                f"{s['conf_exact']}/{s['conf_total']} (non-live: {s['conf_not_live']}/{s['conf_total']}) | "
                f"{s['errors']} | {s['avg_ms']} | {s['p95_ms']} |"
            )
        lines.append("")

    if stats_before and stats_after:
        lines.append("## Statistik Server Web Search (`/stats`)")
        lines.append("")
        q_before = stats_before.get("queries", {})
        q_after = stats_after.get("queries", {})
        lines.append(
            f"- Sebelum uji: total={q_before.get('total')}, ok={q_before.get('ok')}, "
            f"captcha={q_before.get('captcha')}, errors={q_before.get('errors')}, rss_mb={stats_before.get('rss_mb')}"
        )
        lines.append(
            f"- Sesudah uji: total={q_after.get('total')}, ok={q_after.get('ok')}, "
            f"captcha={q_after.get('captcha')}, errors={q_after.get('errors')}, rss_mb={stats_after.get('rss_mb')}"
        )
        lines.append("")

    if active_providers:
        lines.append("## Rincian Per Kasus")
        lines.append("")
        header_cols = ["ID", "Grup", "Query Faskes (Kota)", "Target"]
        for prov in active_providers:
            header_cols.append(f"`{prov}` Status & Hasil")
        lines.append("| " + " | ".join(header_cols) + " |")
        lines.append("|" + "|".join(["---"] * len(header_cols)) + "|")
        for idx, case in enumerate(BENCHMARK_CASES):
            cells = [
                case["id"],
                case["group"],
                f"{case['facility_name']} ({case['city']})",
                case["expected"],
            ]
            for prov in active_providers:
                row = results_by_provider[prov][idx]
                flag = "OK" if row["ok"] else "MISS"
                cells.append(
                    f"**{row['status']}** [{flag}] ({row['elapsed_ms']}ms)<br>"
                    f"{row['matched_name']} · {row['matched_city']}"
                )
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    if doctor_rows:
        lines.append("## Eksplorasi Pencarian Dokter + Faskes (`web_search`)")
        lines.append("")
        lines.append("| ID | Query | Jumlah Hasil | Judul Teratas | Waktu (ms) |")
        lines.append("|---|---|---:|---|---:|")
        for d in doctor_rows:
            lines.append(f"| {d['id']} | {d['query']} | {d['count']} | {d['top_title']} | {d['elapsed_ms']} |")
        lines.append("")

    report = "\n".join(lines)
    return report, {"summaries": summaries, "results": results_by_provider, "skipped": skipped_providers}


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Google Places vs Web Search internal untuk Medika.")
    parser.add_argument("--web-search-url", default=None, help="Override URL layanan web search internal saat runtime.")
    parser.add_argument("--provider", choices=("both", "google_places", "web_search"), default="both")
    parser.add_argument("--delay", type=float, default=0.5, help="Jeda detik antar query web search (default: 0.5).")
    parser.add_argument("--include-doctors", action="store_true", help="Sertakan uji eksplorasi query dokter + faskes.")
    parser.add_argument("--output", default=None, help="Simpan laporan Markdown ke berkas.")
    args = parser.parse_args()

    report, _ = run_benchmark(
        web_search_url=args.web_search_url,
        provider_mode=args.provider,
        delay=max(0.0, args.delay),
        include_doctors=args.include_doctors,
    )
    print(report)
    if args.output:
        Path(args.output).write_text(report, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
