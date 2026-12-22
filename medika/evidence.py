"""Validate model observations before they can influence rules or directory queries."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

MONTHS = {
    "januari": 1, "january": 1, "jan": 1,
    "februari": 2, "february": 2, "feb": 2,
    "maret": 3, "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mei": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6,
    "juli": 7, "july": 7, "jul": 7,
    "agustus": 8, "august": 8, "agu": 8, "ags": 8, "agt": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9,
    "oktober": 10, "october": 10, "okt": 10, "oct": 10,
    "november": 11, "nov": 11,
    "desember": 12, "december": 12, "des": 12, "dec": 12,
}
WORDS = {"nol": 0, "satu": 1, "sehari": 1, "dua": 2, "tiga": 3, "empat": 4,
         "lima": 5, "enam": 6, "tujuh": 7, "delapan": 8, "sembilan": 9,
         "sepuluh": 10, "sebelas": 11, "dua belas": 12, "tiga belas": 13, "empat belas": 14,
         "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
         "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
         "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14}


def supported(value: str, text: str) -> bool:
    # Accommodate OCR whitespace only. Never fuzzy-correct a person's name or date.
    return bool(value and text and re.sub(r"\s+", "", value).casefold()
                in re.sub(r"\s+", "", text).casefold())


def statement_quote(value: str, text: str) -> str | None:
    """Recover a literal statement span when only separators differ.

    Keep every word, number and negation in order; never fuzzy-match meaning or
    apply this tolerance to names, dates, or identifiers.
    """
    words = re.findall(r"\w+", value, flags=re.UNICODE)
    if not words:
        return None
    pattern = r"(?<!\w)" + r"\W+".join(re.escape(word) for word in words) + r"(?!\w)"
    negated_predicate = (
        r"\b(?:tidak|bukan|belum)\s+(?:sedang\s+)?(?:sakit|dalam\s+keadaan\s+sakit|memerlukan\s+istirahat|perlu\s+beristirahat)\b"
        r"|\b(?:not|no)\s+(?:sick|ill|unwell|needing\s+rest|rest\s+needed)\b"
    )
    if re.search(negated_predicate, value, flags=re.IGNORECASE):
        return None
    for match in re.finditer(pattern, text, flags=re.IGNORECASE):
        prefix = text[max(0, match.start() - 60):match.start()]
        if not re.search(r"\b(?:tidak|bukan|belum|not|no)(?:\s+(?:sedang|terbukti|dinyatakan))?\s*$", prefix, flags=re.IGNORECASE):
            return match.group()
    return None


_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))
_DATE_PATTERNS = (
    (re.compile(r"(?<!\d)(\d{4})\s*[-/]\s*(\d{1,2})\s*[-/]\s*(\d{1,2})(?!\d)"), "ymd"),
    (re.compile(r"(?<!\d)(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4})(?!\d)"), "dmy"),
    (re.compile(r"(?<!\d)(\d{1,2})\s*(" + _MONTH_ALT + r")\.?\s*(\d{4})(?!\d)"), "text"),
    (re.compile(r"(?<![a-z])(" + _MONTH_ALT + r")\.?\s+(\d{1,2}),?\s*(\d{4})(?!\d)"), "mdy_text"),
)
_SHORT_YEAR_DATE = re.compile(r"(?<![\d/.-])(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{2})(?!\d)")
_PARTIAL_NUMERIC = re.compile(r"(?<![\d/.-])(\d{1,2})\s*[/.\-]\s*(\d{1,2})(?![\d/.-])")
_PARTIAL_TEXT = re.compile(r"(?<!\d)(\d{1,2})\s*(" + _MONTH_ALT + r")\b", re.IGNORECASE)
_WORD_PATTERNS = tuple(
    (re.compile(re.escape(word) + r"(?:\s+(?:hari|days?))?"), WORDS[word])
    for word in sorted(WORDS, key=len, reverse=True)
)


def parse_date_quote(raw: str) -> date | None:
    found: set[date] = set()
    lowered = raw.casefold()
    for pattern, kind in _DATE_PATTERNS:
        for match in pattern.finditer(lowered):
            a, b, c = match.groups()
            try:
                if kind == "ymd":
                    value = date(int(a), int(b), int(c))
                elif kind == "mdy_text":
                    value = date(int(c), MONTHS[a], int(b))
                else:
                    value = date(int(c), MONTHS[b] if kind == "text" else int(b), int(a))
            except ValueError:
                return None
            found.add(value)
    for match in _SHORT_YEAR_DATE.finditer(lowered):
        try:
            found.add(date(2000 + int(match[3]), int(match[2]), int(match[1])))
        except ValueError:
            return None
    return next(iter(found)) if len(found) == 1 else None


def partial_date_parts(raw: str) -> tuple[int, int] | None:
    """Read an explicit day/month, never invent digits or accept an invalid full date."""
    if any(pattern.search(raw.casefold()) for pattern, _ in _DATE_PATTERNS) or _SHORT_YEAR_DATE.search(raw):
        return None
    parts = {(int(m[1]), int(m[2])) for m in _PARTIAL_NUMERIC.finditer(raw)}
    parts.update((int(m[1]), MONTHS[m[2].casefold()]) for m in _PARTIAL_TEXT.finditer(raw))
    return next(iter(parts)) if len(parts) == 1 else None


def contextual_date(raw: str, anchors: list[date], years: set[int] | None = None) -> date | None:
    """Resolve a missing year from related dates on this letter, including New Year."""
    parts = partial_date_parts(raw)
    if not parts:
        return None
    day, month = parts
    possible = set()
    candidate_years = {a.year + offset for a in anchors for offset in (-1, 0, 1)} if anchors else (years or set())
    for year in candidate_years:
        try:
            value = date(year, month, day)
        except ValueError:
            continue
        # More than one plausible interpretation remains unresolved, rather than choosing a year arbitrarily.
        if not anchors or all(abs((value - anchor).days) <= 183 for anchor in anchors):
            possible.add(value)
    return next(iter(possible)) if len(possible) == 1 else None


def parse_days_quote(raw: str) -> int | None:
    nums = {int(n) for n in re.findall(r"(?<!\d)\d{1,4}(?!\d)", raw)}
    if len(nums) == 1:
        value = next(iter(nums))
        # Written number in parentheses must agree with the digits.
        parens = re.search(r"\(([^)]+)\)", raw.casefold())
        if parens and parens[1].strip() in WORDS and WORDS[parens[1].strip()] != value:
            return None
        return value
    cleaned = re.sub(r"[().]", "", raw.casefold()).strip()
    for pattern, val in _WORD_PATTERNS:
        if pattern.fullmatch(cleaned):
            return val
    return None


def ground_extraction(raw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Return grounded fields, auditable provenance, and date evidence violations.

    Provenance is built here, never accepted from the model or browser. An absent
    quote cannot be replaced by an unrelated date elsewhere in the document.
    """
    clean = dict(raw)
    text = raw.get("transcribed_text") or ""
    if not isinstance(text, str):
        text = ""
    evidence: dict[str, Any] = {}
    issues: list[str] = []
    for key in ("patient_name", "doctor_name", "facility_name", "facility_address", "facility_city",
                "issue_city", "letter_number", "sip_number", "stamp_text", "sick_statement"):
        value = raw.get(key)
        if key == "sick_statement" and isinstance(value, str):
            value = statement_quote(value, text)
            clean[key] = value
        if isinstance(value, str) and supported(value, text):
            evidence[key] = {"source": "transcription", "quote": value}
        else:
            clean[key] = None
    if clean.get("has_stamp") is not True:
        clean["stamp_text"] = None
        evidence.pop("stamp_text", None)

    anchor_quotes = {key: raw.get("raw_" + key) for key in ("issue_date", "rest_start", "rest_end")}
    anchor_quotes = {key: quote for key, quote in anchor_quotes.items()
                     if isinstance(quote, str) and supported(quote, text)}
    anchors = [value for quote in anchor_quotes.values() if (value := parse_date_quote(quote))]
    year_quotes = {key: quote for key, quote in anchor_quotes.items() if re.fullmatch(r"\s*20\d{2}\s*", quote)}
    years = {int(quote.strip()) for quote in year_quotes.values()}

    for key, label in (("issue_date", "tanggal terbit"), ("rest_start", "tanggal mulai"),
                       ("rest_end", "tanggal selesai"), ("rest_days", "durasi")):
        quote = raw.get("raw_" + key)
        # Duration uses raw_rest_days, other fields use raw_issue_date, etc.
        value = None
        if isinstance(quote, str) and quote:
            if not supported(quote, text):
                issues.append(f"Kutipan {label} tidak didukung transkripsi dokumen.")
            else:
                parsed = parse_days_quote(quote) if key == "rest_days" else parse_date_quote(quote)
                context_used = False
                if parsed is None and key != "rest_days":
                    parsed = contextual_date(quote, anchors, years)
                    context_used = parsed is not None
                value = parsed if key == "rest_days" else parsed.isoformat() if parsed else None
                if value is None:
                    issues.append(f"Kutipan {label} tidak dapat diinterpretasikan secara pasti: {quote}.")
                else:
                    evidence[key] = {"source": "contextual" if context_used else "transcription", "quote": quote}
                    if context_used:
                        evidence[key].update(rule="day_month_with_related_letter_year",
                                             context=[{"field": field, "quote": anchor} for field, anchor in anchor_quotes.items()
                                                      if parse_date_quote(anchor) or field in year_quotes],
                                             resolved_date=value)
                    if not context_used and raw.get(key) is not None and raw[key] != value:
                        issues.append(f"Nilai {label} dari model berbeda dengan kutipan {quote}.")
        if key == "rest_days" and value is not None and value > 3650:
            issues.append("Durasi pada kutipan melampaui batas pemeriksaan periode istirahat.")
            value = None
        clean[key] = value

    start = date.fromisoformat(clean["rest_start"]) if clean.get("rest_start") else None
    end = date.fromisoformat(clean["rest_end"]) if clean.get("rest_end") else None
    days = clean.get("rest_days")
    if start and end and days is None and not raw.get("raw_rest_days"):
        calculated_days = (end - start).days + 1
        if 1 <= calculated_days <= 3650:
            clean["rest_days"] = calculated_days
            evidence["rest_days"] = {"source": "calculated", "rule": "end - start + 1",
                                     "inputs": ["rest_start", "rest_end"]}
        else:
            issues.append("Rentang tanggal terbalik atau melampaui batas pemeriksaan periode istirahat.")
    elif start and type(days) is int and days >= 1 and end is None and not raw.get("raw_rest_end"):
        try:
            clean["rest_end"] = (start + timedelta(days=days - 1)).isoformat()
            evidence["rest_end"] = {"source": "calculated", "rule": "start + days - 1",
                                    "inputs": ["rest_start", "rest_days"]}
        except OverflowError:
            issues.append("Perhitungan tanggal selesai melampaui kalender yang didukung.")
    # A date in the issue line is deliberately never reused as the rest start.
    return clean, evidence, issues
