"""Conservative public name/education signals. Never authorize a facility here."""
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .doctor_sources import source_url

_EDUCATION = re.compile(
    r"\b(?:s\.?\s*ked|s\.?\s*kg|pendidikan dokter(?: gigi)?|profesi dokter(?: gigi)?|"
    r"(?:mahasiswa|alumni|lulusan|sarjana|program studi|prodi|s1)\s+(?:fakultas )?kedokteran(?: gigi)?|"
    r"bachelor of (?:medicine|dentistry)|medical student|koas(?:isten)?|dokter muda|"
    r"mahasiswa (?:profesi dokter|kedokteran)|fakultas kedokteran(?: gigi)?)\b", re.I)
_PROFESSION = re.compile(r"\b(?:dokter (?:umum|gigi|spesialis)|physician|dentist|sp\.\s*[a-z]{1,5}\b)", re.I)
_LEVELS = {"name_only": 1, "medical_education": 2, "doctor_found_unlinked": 3, "affiliation_indication": 4}


def public_signal(tokens, title, snippet, url):
    """Require the full name in one field, never splice names across results."""
    if len(tokens) < 2:
        return None
    name = re.compile(r"\b" + r"[\s.\-]+".join(map(re.escape, tokens)) + r"\b", re.I)
    host = urlsplit(source_url(url) or "").hostname or ""
    school = (host.endswith(".ac.id") or host in {"pddikti.kemdiktisaintek.go.id", "pddikti.kemdikbud.go.id",
                                                  "linkedin.com", "www.linkedin.com", "id.linkedin.com"})
    grade = None
    for field in (title, snippet):
        for hit in name.finditer(field or ""):
            grade = grade or "name_only"
            before = field[max(0, hit.start()-70):hit.start()]
            after = field[hit.end():hit.end()+100]
            education_prefix = re.search(_EDUCATION.pattern + r"[\s:|,-]*$", before, re.I)
            if ((not education_prefix and re.search(r"\b(?:dr|(?i:drg|dokter))\.?\s*$", before))
                    or re.match(r"^[\s,|.:–—-]*(?:(?:adalah|merupakan) (?:seorang )?)?" + _PROFESSION.pattern, after, re.I)):
                return "doctor_found_unlinked"
            if school and (_EDUCATION.match(after.lstrip(" ,.:|-–—·")) or education_prefix):
                grade = "medical_education"
    return grade


def strongest_identity(*records):
    """Keep the best individual result. Never combine a name from one result with another's role."""
    return max((r for r in records if r), key=lambda r: (
        _LEVELS.get(r["status"], 0), bool(r.get("source_url"))), default=None)


def snippet_identity(tokens, item, checked_at):
    # Lisa can supply usable text with an opaque redirect. Never display that redirect as a source.
    url = source_url(item.get("url"))
    title, snippet = str(item.get("title") or "")[:180], str(item.get("snippet") or "")[:500]
    signal = public_signal(tokens, title, snippet, url)
    if signal:
        return {"status": signal, "matched_title": title, "matched_snippet": snippet,
                "source_url": url, "source_domain": urlsplit(url).hostname if url else None,
                "source": "web_search_live", "evidence_structure": "search_snippet",
                "evidence_level": "search_snippet", "facility_matched": False, "checked_at": checked_at}


def assess_candidates(tokens, result):
    """Check the profession next to the name in every non-official candidate."""
    if result["status"] == "matched_at_facility":
        return result
    best = result.get("identity_candidate")
    for record in result.get("evidence") or [result.get("matched_record")]:
        if not record:
            continue
        signal = public_signal(tokens, record.get("matched_title"), record.get("matched_snippet"), record.get("source_url"))
        if signal:
            if signal == "doctor_found_unlinked" and record.get("status") == "affiliation_indication":
                signal = "affiliation_indication"
            best = strongest_identity({**record, "status": signal}, best)
    if best:
        others = [r for r in result.get("evidence", []) if r.get("source_url") != best.get("source_url")]
        return {**result, "status": best["status"], "matched_record": best, "evidence": [best, *others[:4]],
                "checked_at": best.get("checked_at")}
    if result["status"] in {"doctor_found_unlinked", "affiliation_indication"}:
        return {**result, "status": "identity_uncertain"}
    return result


def search_identity(adapter, tokens, first):
    """Only query indexed public snippets, without logging into any service."""
    name = '"' + ' '.join(tokens) + '"'
    queries = [
        ("medical_education", name + " (site:pddikti.kemdiktisaintek.go.id OR site:pddikti.kemdikbud.go.id OR site:linkedin.com/in OR site:ac.id) (kedokteran OR dokter OR S.Ked)"),
        ("public_name", name),
    ]
    deadline = time.monotonic() + min(16.0, adapter.timeout)
    attempts = list(first.get("attempts") or [])
    best = None
    if first["status"] in _LEVELS and first.get("matched_record"):
        best = {**first["matched_record"], "status": first["status"]}
    error = None
    for phase, query in queries:
        remaining = deadline - time.monotonic()
        if remaining < 1:
            items, error = [], "budget_exhausted"
        else:
            try:
                items, error, _, _ = adapter._queued_search(query, user_agent="MedikaDoctorLookup/1.0",
                                                           budget=remaining, read_cap=min(10.0, remaining))
            except Exception:
                items, error = [], "upstream_error"
        attempts.append({"provider": "web_search_live", "phase": phase, "status": error or "completed",
                         "candidate_count": len(items)})
        if error:
            break
        checked_at = datetime.now(timezone.utc).isoformat()
        for item in items:
            best = strongest_identity(best, snippet_identity(tokens, item, checked_at))
        if best and best["status"] == "doctor_found_unlinked":
            break
    result = {**first, "attempts": attempts, "search_incomplete": bool(error or first.get("search_incomplete"))}
    if best:
        result.update(status=best["status"], matched_record=best, evidence=[best], checked_at=best.get("checked_at"))
    elif error:
        result["status"] = "quota_exceeded" if error == "quota_exceeded" else "lookup_error"
    return result
