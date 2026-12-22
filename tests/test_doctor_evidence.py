from datetime import datetime, timedelta, timezone

import httpx
import pytest

from medika.directory import WebSearchAdapter
from medika.doctors import doctor_assessment
from medika import doctor_sources as sources

DOCTOR = "dr. Budi Santoso"
FACILITY = "Klinik Harapan Cibubur"
URL = "https://clinic.example.org/dokter/budi"
TEXT = "dr. Budi Santoso\nJadwal praktik di Klinik Harapan Cibubur, Depok."


def adapter(monkeypatch, results, page=None):
    calls, pages = [], []

    def search(query, **kwargs):
        calls.append(query)
        return results[len(calls)-1] if isinstance(results, list) else results

    def reader(url, **kwargs):
        pages.append(url)
        return page or {"status": "read", "url": URL, "text": TEXT, "published": None}

    a = WebSearchAdapter("https://search.example.org", official_sources={"clinic.example.org": ("Klinik Harapan",)}, page_reader=reader, url_resolver=lambda *args, **kwargs: None)
    monkeypatch.setattr(a, "_fetch_search_results", search)
    return a, calls, pages


def item(url=URL, text=TEXT):
    return {"title": f"Profil Dokter {DOCTOR}", "snippet": text, "url": url}


def test_official_page_has_auditable_evidence_and_stops(monkeypatch):
    a, calls, pages = adapter(monkeypatch, ([item()], None))
    result, note = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert note is None and result["status"] == "matched_at_facility"
    record = result["matched_record"]
    assert record["source_url"] == URL
    assert record["evidence_level"] == "official_page"
    assert record["location_status"] == "matched"
    assert record["source_date"] is None and record["checked_at"]
    assert len(calls) == 1 and pages == [URL]
    assessment = doctor_assessment({"doctor_lookup_status": result["status"], "doctor_matched_record": record}, DOCTOR, FACILITY)
    assert assessment["assessment"] == "Tercantum pada sumber resmi"
    assert "Tanggal pembaruan sumber tidak tersedia" in assessment["detail"]


@pytest.mark.parametrize("page", [
    {"status": "source_unavailable"},
    {"status": "read", "url": URL, "text": TEXT, "published": "2000-01-01"},
    {"status": "read", "url": URL, "text": TEXT.replace("Cibubur", "Cikarang")},
    {"status": "read", "url": URL, "text": TEXT.replace("Depok", "Medan")},
    {"status": "read", "url": URL, "text": "dr. Budi Santoso\nPernah praktik di Klinik Harapan Cibubur, Depok."},
    {"status": "read", "url": URL, "text": "dr. Budi Santoso\ndr. Andi Wijaya praktik di Klinik Harapan Cibubur, Depok."},
    {"status": "read", "url": "https://impostor.example.net/dokter/budi", "text": TEXT},
])
def test_insufficient_conflicting_or_old_page_never_confirms(monkeypatch, page):
    a, calls, pages = adapter(monkeypatch, ([item()], None), page)
    result, _ = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] != "matched_at_facility"
    assert len(calls) == 3
    assert pages == [URL]  # Cached across queries, not repeatedly fetched.


def test_third_party_cooccurrence_remains_indication(monkeypatch):
    a, calls, pages = adapter(monkeypatch, ([item("https://directory.example.org/budi")], None))
    result, _ = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "affiliation_indication"
    assert calls == ["site:clinic.example.org dr budi santoso", "dr budi santoso Klinik Harapan Cibubur"]
    assert not pages
    assert result["matched_record"]["source_url"].startswith("https://directory.")


@pytest.mark.parametrize("name,clinic,location,expected", [
    ("Budi Santosa", "Klinik Sehatt", "", "matched_at_facility"),
    ("Budi Satnoso", "Klinik Sehat", "", "matched_at_facility"),
    ("Budi Santosa", "Klinik Sehatt", ", Kota Medan", "doctor_found_unlinked"),
    ("Budi Saputra", "Klinik Sehat", "", "not_found"),
    ("Budi Santoso", "Klinik Sentosa", "", "doctor_found_unlinked"),
    ("Budi Santoso", "rumah bagi warga sehat", "", "doctor_found_unlinked"),
])
def test_doctor_and_clinic_match_without_requiring_city(monkeypatch, name, clinic, location, expected):
    text = f"dr. {name}\nJadwal praktik di {clinic}{location}."
    page = {"status": "read", "url": URL, "text": text}
    a, calls, _ = adapter(monkeypatch, ([{"title": "Profil Dokter", "snippet": text, "url": URL}], None), page)
    a.official_sources = {"clinic.example.org": ("Klinik Sehat",)}
    result, note = a.lookup_doctor(DOCTOR, "Klinik Sehat", "Depok")
    assert note is None and result["status"] == expected
    if expected == "matched_at_facility":
        assert calls == ["site:clinic.example.org dr budi santoso"]
        assert result["matched_record"]["location_status"] == "unknown"
        assessment = doctor_assessment({"doctor_lookup_status": result["status"],
                                       "doctor_matched_record": result["matched_record"]}, DOCTOR, "Klinik Sehat")
        assert assessment["points"] == 4 and "Kecocokan kota belum dapat ditentukan" in assessment["detail"]


@pytest.mark.parametrize("publishers_branch, link_label, doctor_branch, expected", [
    (FACILITY, "Website Resmi", FACILITY, "matched_at_facility"),
    ("Klinik Harapan Cikarang", "Website Resmi", FACILITY, "affiliation_indication"),
    (FACILITY, "Artikel terkait", FACILITY, "affiliation_indication"),
    (FACILITY, "Website Resmi", "Klinik Harapan Cikarang", "affiliation_indication"),
])
def test_discovered_private_source_requires_a_government_referral_and_matching_doctor_page(
    monkeypatch, publishers_branch, link_label, doctor_branch, expected,
):
    authority = "https://keslan.kemkes.go.id/wisatamedis/detail/1"
    opaque = "https://www.google.com/goto?url=opaque"
    pages = []

    def search(query, **kwargs):
        return ([{"url": authority}] if "site:keslan.kemkes.go.id" in query else [item(opaque)]), None

    def reader(url, *, allowed_domains, **kwargs):
        pages.append(url)
        if url == authority:
            assert allowed_domains == ["keslan.kemkes.go.id"]
            return {"status": "read", "url": url, "title": publishers_branch, "text": "Depok",
                    "links": [{"href": "https://clinic.example.org", "label": link_label}]}
        assert allowed_domains == ["clinic.example.org"]
        return {"status": "read", "url": url, "text": TEXT.replace(FACILITY, doctor_branch)}

    a = WebSearchAdapter("https://search.example.org", official_sources={}, page_reader=reader,
                         url_resolver=lambda value, **kwargs: URL if value == opaque else None)
    monkeypatch.setattr(a, "_fetch_search_results", search)
    result, note = a.lookup_doctor(DOCTOR, FACILITY, "Depok")

    assert note is None and result["status"] == expected
    if expected == "matched_at_facility":
        assert result["matched_record"]["source_url"] == URL
        assert result["matched_record"]["source_authority_url"] == authority
    assert pages == ([authority, URL] if publishers_branch == FACILITY and link_label == "Website Resmi" else [authority])


def test_discovered_government_roster_can_confirm_without_a_registered_domain(monkeypatch):
    url = "https://puskesmas-harapan.depok.go.id/jadwal-dokter"
    facility = "Puskesmas Harapan Cibubur"
    a, _, pages = adapter(monkeypatch, ([item(url, TEXT.replace(FACILITY, facility))], None),
        {"status": "read", "url": url, "text": TEXT.replace(FACILITY, facility)})

    result, note = a.lookup_doctor(DOCTOR, facility, "Depok")

    assert note is None and result["status"] == "matched_at_facility"
    assert result["matched_record"]["discovery_method"] == "government_doctor_page"
    assert pages == [url]


@pytest.mark.parametrize("verified", [True, False])
def test_clinic_roster_without_doctor_in_search_result_requires_a_verified_site(monkeypatch, verified):
    facility = "Klinik Pratama Harapan Bandung"
    authority = "https://keslan.kemkes.go.id/wisatamedis/detail/1"
    roster = "https://clinic.example.org/dokter"
    queries, opened = [], []

    def search(query, **kwargs):
        queries.append(query)
        if query == "jadwal dokter Klinik Harapan Bandung":
            return [{"title": "Jadwal Dokter Klinik Harapan Bandung", "url": roster}], None
        if verified and query.startswith("site:keslan.kemkes.go.id"):
            return [{"url": authority}], None
        return [], None

    def read(url, *, allowed_domains, **kwargs):
        opened.append(url)
        if url == authority:
            assert allowed_domains == ["keslan.kemkes.go.id"]
            return {"status": "read", "url": url, "title": facility, "text": "Bandung",
                    "links": [{"href": roster, "label": "Website resmi"}]}
        assert allowed_domains == ["clinic.example.org"]
        return {"status": "read", "url": url, "text": f"{DOCTOR}\nJadwal praktik di {facility}."}

    a = WebSearchAdapter("https://search.example.org", official_sources={}, page_reader=read)
    monkeypatch.setattr(a, "_fetch_search_results", search)
    result, note = a.lookup_doctor(DOCTOR, facility, "Kota Bandung")

    assert note is None
    assert queries[:3] == [
        "dr budi santoso Klinik Harapan Bandung",
        "jadwal dokter Klinik Harapan Bandung",
        "site:keslan.kemkes.go.id Klinik Harapan Bandung",
    ]
    assert result["status"] == ("matched_at_facility" if verified else "not_found")
    assert opened == ([authority, roster] if verified else [])


def test_registered_homepage_follows_only_same_origin_roster(monkeypatch):
    home = "https://clinic.example.org/"
    roster = "https://clinic.example.org/tim-medis"
    pages = {
        home: {"navigation_links": [
            {"href": "https://other.example.org/jadwal-dokter", "label": "Jadwal Dokter"},
            {"href": "/tim-medis", "label": "Tim Medis"},
        ]},
        roster: {"title": "Jadwal Dokter", "text": TEXT},
    }
    opened = []

    def read(url, *, allowed_domains, **kwargs):
        assert allowed_domains == ["clinic.example.org"]
        opened.append(url)
        return {"status": "read", "url": url, **pages[url]}

    a = WebSearchAdapter("https://search.example.org", official_sources={"clinic.example.org": (FACILITY,)},
                         page_reader=read)
    monkeypatch.setattr(a, "_fetch_search_results", lambda *a, **k: ([{"url": home}], None))
    result, note = a.lookup_doctor(DOCTOR, FACILITY, "Depok")

    assert note is None and result["status"] == "matched_at_facility"
    assert result["matched_record"]["discovery_method"] == "official_roster_link"
    assert opened == [home, roster]


def test_kemenkes_doctor_profiles_include_localized_paths():
    for prefix in ("", "/id", "/en"):
        url = f"https://rs.kemkes.go.id{prefix}/doctors/urologi/budi"
        assert sources.government_doctor_domain(url) == "rs.kemkes.go.id"
    assert sources.government_doctor_domain("https://rs.kemkes.go.id/en/articles/doctor") is None


def test_kemenkes_index_can_recover_referral_before_searching_the_hospital_site(monkeypatch):
    facility = "RS Harapan Cibubur"
    authority = "https://keslan.kemkes.go.id/Wisatamedis/detail/1"
    index = "https://keslan.kemkes.go.id/Wisatamedis?search=harapan+cibubur"
    homepage = "https://clinic.example.org/"
    text = TEXT.replace(FACILITY, facility)
    queries, pages = [], []

    def search(query, **kwargs):
        queries.append(query)
        return [item(URL, text)], None

    def read(url, *, allowed_domains, **kwargs):
        pages.append(url)
        if url == index:
            assert allowed_domains == ["keslan.kemkes.go.id"]
            parser = sources._PageText()
            parser.feed(f'<h3>RS Harapan Cikarang</h3><a href="/Wisatamedis/detail/2">Lihat Detail</a>'
                        f'<h3>{facility}</h3><a href="{authority}">Lihat Detail</a>')
            return {"status": "read", "url": url, **parser.evidence()}
        if url == authority:
            assert allowed_domains == ["keslan.kemkes.go.id"]
            return {"status": "read", "url": url, "title": facility, "text": "Depok",
                    "links": [{"href": homepage, "label": "Kunjungi Website"}]}
        assert allowed_domains == ["clinic.example.org"]
        return {"status": "read", "url": url, "text": text}

    a = WebSearchAdapter("https://search.example.org", official_sources={}, page_reader=read)
    monkeypatch.setattr(a, "_fetch_search_results", search)
    result, note = a.lookup_doctor(DOCTOR, facility, "Depok")

    assert note is None and result["status"] == "matched_at_facility"
    assert result["matched_record"]["source_authority_url"] == authority
    assert queries == ["site:clinic.example.org dr budi santoso"]
    assert pages == [index, authority, homepage, URL]


def test_government_referral_allows_a_public_site_search_before_lisa(monkeypatch):
    facility = "RS Harapan Cibubur"
    authority = "https://keslan.kemkes.go.id/Wisatamedis/detail/1"
    index = "https://keslan.kemkes.go.id/Wisatamedis?search=harapan+cibubur"
    branch = "https://clinic.example.org/cibubur/"
    search_url = "https://clinic.example.org/?s=budi+santoso"
    pages = {
        index: {"links": [{"heading": facility, "href": authority}]},
        authority: {"title": facility, "text": "Depok", "links": [{"href": branch, "label": "Website"}]},
        branch: {"public_search_actions": ["https://clinic.example.org/"]},
        search_url: {"links": [{"href": "https://other.example.org/dokter/budi", "label": DOCTOR},
                               {"href": "/booking/budi", "label": DOCTOR},
                               {"href": URL, "label": DOCTOR}]},
        URL: {"text": TEXT.replace(FACILITY, facility)},
    }
    opened = []

    def read(url, **kwargs):
        opened.append(url)
        return {"status": "read", "url": url, **pages[url]}

    a = WebSearchAdapter("https://search.example.org", official_sources={}, page_reader=read)
    monkeypatch.setattr(a, "_fetch_search_results", lambda *a, **k: pytest.fail("The verified site already has the profile"))
    result, note = a.lookup_doctor(DOCTOR, facility, "Depok")
    assert note is None and result["status"] == "matched_at_facility"
    assert result["matched_record"]["source_url"] == URL
    assert result["matched_record"]["source_authority_url"] == authority
    assert result["matched_record"]["discovery_method"] == "official_site_search"
    assert opened == [index, authority, branch, search_url, URL]


def test_lisa_read_timeout_ends_search_without_resending_under_a_shorter_deadline():
    requests = []

    def fail(request):
        requests.append(request)
        raise httpx.ReadTimeout("no response")

    a = WebSearchAdapter("https://search.example.org", official_sources={})
    try:
        a._http_client = httpx.Client(transport=httpx.MockTransport(fail))
        result, note = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
        assert note == "upstream_error" and result["status"] == "lookup_error"
        assert len(requests) == 1
        assert requests[0].extensions["timeout"]["read"] >= 15
        assert result["attempts"][0]["status"] == "read_timeout"
    finally:
        a.close()


def test_known_official_site_is_tried_first_and_unlinked_profile_does_not_stop_search(monkeypatch):
    a, calls, _ = adapter(monkeypatch, [([item("https://directory.example.org/budi", "Dokter umum di RS Lain, Medan.")], None), ([item()], None)])
    result, _ = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "matched_at_facility"
    assert calls[0].startswith("site:clinic.example.org")
    assert "Klinik Harapan Cibubur" in calls[1]


def test_second_search_error_is_not_reported_as_not_found(monkeypatch):
    a, _, _ = adapter(monkeypatch, [([], None), ([], "schema_error"), ([], None)])
    result, note = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "lookup_error" and note == "schema_error"
    assert result["search_incomplete"] is True


def test_error_does_not_erase_existing_evidence(monkeypatch):
    a, _, _ = adapter(monkeypatch, [([item("https://directory.example.org/budi")], None), ([], "quota_exceeded")])
    result, note = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "affiliation_indication"
    assert result["search_incomplete"] and note == "quota_exceeded"


def test_future_source_is_not_current_evidence(monkeypatch):
    future = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
    a, _, _ = adapter(monkeypatch, ([item()], None), {"status": "read", "url": URL, "text": TEXT, "published": future})
    result, _ = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "affiliation_indication"


def test_same_name_different_specialty_does_not_confirm(monkeypatch):
    a, _, _ = adapter(monkeypatch, ([item(text=TEXT + " Sp.PD")], None),
        {"status": "read", "url": URL, "text": TEXT + " Sp.PD"})
    result, _ = a.lookup_doctor(DOCTOR + ", Sp.JP", FACILITY, "Depok")
    assert result["status"] == "doctor_found_unlinked"
    assert result["matched_record"]["specialty_status"] == "conflict"


def test_same_brand_hospital_does_not_confirm_a_clinic(monkeypatch):
    a, _, pages = adapter(monkeypatch, ([item(text=TEXT.replace("Klinik", "RS"))], None))
    result, _ = a.lookup_doctor(DOCTOR, "RS Harapan Cibubur", "Depok")
    assert result["status"] != "matched_at_facility"
    assert pages == [sources.FACILITY_AUTHORITY_INDEX + "?search=harapan+cibubur"]


def test_legacy_snippet_match_is_not_displayed_as_confirmation():
    record = {"matched_title": "Dokter Budi Santoso", "facility_matched": True}
    result = doctor_assessment({"doctor_lookup_status": "matched_at_facility", "doctor_matched_record": record}, DOCTOR, FACILITY)
    assert result["status"] == "partial" and result["points"] == 3


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///etc/passwd", "https://localhost/x", "http://127.0.0.1/", "http://169.254.169.254/", "https://u:p@example.com/", "https://example.com:8000/"])
def test_unsafe_source_links_are_rejected(url):
    assert sources.source_url(url) is None


def test_explicit_google_target_unwraps_but_opaque_target_does_not():
    assert sources.source_url("https://www.google.com/url?q=https%3A%2F%2Frscm.co.id%2Fdokter") == "https://rscm.co.id/dokter"
    assert sources.source_url("https://www.google.com/goto?url=opaque") is None
    assert sources.official_domain("https://rscm.co.id.attacker.org/", ["rscm.co.id"]) is None


def test_parser_excludes_shared_footer_navigation_and_scripts():
    parser = sources._PageText()
    parser.feed('<nav>dr. Budi Santoso</nav><p>Profil Dokter Lain</p><footer>Klinik Harapan Cibubur Depok</footer><script>steal()</script>')
    assert parser.text() == "Profil Dokter Lain"


def test_authority_website_links_come_from_visible_profile_content():
    parser = sources._PageText()
    parser.feed('<nav><a href="https://navigation.example.org/">Website</a></nav>'
                '<a hidden href="https://hidden.example.org/">Website</a>'
                '<a href="https://[">Website</a>'
                '<a href="https://www.clinic.example.org/cabang/">Kunjungi Website</a>')
    page = {"url": "https://keslan.kemkes.go.id/wisatamedis/detail/1", **parser.evidence()}

    assert sources.facility_website_urls(page) == {"clinic.example.org": "https://www.clinic.example.org/cabang/"}


def test_only_a_same_origin_public_get_search_form_is_used():
    parser = sources._PageText()
    parser.feed('<form action="/" method="post"><input name="s"></form>'
                '<form action="/booking" method="get"><input name="s"></form>'
                '<form action="https://other.example.org/" method="get"><input name="s"></form>'
                '<form action="/" method="get"><input name="s"><p>Ignored form text</p></form>')
    page = {"status": "read", "url": URL, **parser.evidence()}

    assert parser.text() == ""
    assert sources.public_doctor_search_url(page, ["budi", "santoso"]) == "https://clinic.example.org/?s=budi+santoso"
    page["public_search_actions"].remove("/")
    assert sources.public_doctor_search_url(page, ["budi", "santoso"]) is None


def test_private_dns_is_rejected_before_connect(monkeypatch):
    monkeypatch.setattr(sources.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, ("127.0.0.1", 443))])
    monkeypatch.setattr(sources, "_PinnedHTTPSConnection", lambda *a, **k: pytest.fail("Private address must never be contacted"))
    assert sources.read_public_page(URL, allowed_domains=["clinic.example.org"])["status"] != "read"


def fake_connection(monkeypatch, status=200, headers=None, body=b""):
    calls = []

    class Response:
        def __init__(self):
            self.status, self.body = status, body

        def getheader(self, name, default=""):
            return (headers or {}).get(name, default)

        def read1(self, size):
            chunk, self.body = self.body[:size], self.body[size:]
            return chunk

    class Connection:
        sock = None

        def __init__(self, host, address, timeout):
            calls.append((host, address))

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(sources, "_public_addresses", lambda host: ["8.8.8.8"])
    monkeypatch.setattr(sources, "_PinnedHTTPSConnection", Connection)
    return calls


def test_page_redirect_cannot_escape_official_registry(monkeypatch):
    calls = fake_connection(monkeypatch, 302, {"Location": "https://attacker.example.net/"})
    assert sources.read_public_page(URL, allowed_domains=["clinic.example.org"])["status"] == "unsafe_source"
    assert len(calls) == 1


def test_page_reader_cannot_silently_change_the_requested_port(monkeypatch):
    calls = fake_connection(monkeypatch)
    result = sources.read_public_page("https://clinic.example.org:80/dokter/budi", allowed_domains=["clinic.example.org"])
    assert result["status"] == "unsafe_source" and not calls


def test_google_resolution_does_not_request_destination(monkeypatch):
    calls = fake_connection(monkeypatch, 302, {"Location": URL})
    assert sources.resolve_google_url("https://www.google.com/goto?url=opaque") == URL
    assert calls == [("www.google.com", "8.8.8.8")]


def test_page_size_is_capped_and_scripts_are_not_executed(monkeypatch):
    fake_connection(monkeypatch, headers={"Content-Type": "text/html"}, body=b"x" * (sources.MAX_PAGE_BYTES+1))
    assert sources.read_public_page(URL, allowed_domains=["clinic.example.org"])["status"] == "source_too_large"


def test_reader_extracts_only_visible_body_and_source_date(monkeypatch):
    fake_connection(monkeypatch, headers={"Content-Type": "text/html"}, body=b'<meta property="article:modified_time" content="2026-12-09"><nav>ignore me</nav><p>dr. Budi Santoso</p><script>ignore()</script>')
    page = sources.read_public_page(URL, allowed_domains=["clinic.example.org"])
    assert page["status"] == "read" and page["text"] == "dr. Budi Santoso"
    assert page["published"] == "2026-12-09"


def test_official_registry_can_only_be_extended_by_server_config():
    registry = sources.official_sources_from_env('{"clinic.example.org":["Klinik Harapan"]}')
    assert registry["clinic.example.org"] == ("Klinik Harapan",)
    with pytest.raises(ValueError):
        sources.official_sources_from_env('{"https://bad.org":["Klinik"]}')


def test_schedule_image_links_are_visible_and_same_origin_only():
    parser = sources._PageText()
    parser.feed('''<img src="/jadwal-dokter.png"><img hidden src="/jadwal-dokter-2.png">
        <img alt="Jadwal Dokter" src="https://other.example.org/s.png">
        <img alt="Jadwal Dokter" src="/sheet.webp"><img src="/logo.jpg">''')
    page = {"status": "read", "url": URL, **parser.evidence()}
    assert sources.linked_doctor_rosters(page) == [
        "https://clinic.example.org/jadwal-dokter.png", "https://clinic.example.org/sheet.webp"]


@pytest.mark.parametrize("mime,kind,method", [
    ("image/png", "PNG", "image_ocr"), ("application/pdf", "PDF", "pdf_ocr"),
])
def test_real_offline_schedule_ocr(monkeypatch, mime, kind, method):
    import io
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1100, 260), "white")
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 46)
    except OSError:
        font = ImageFont.load_default(size=46)
    ImageDraw.Draw(image).multiline_text((25, 20), "Jadwal Dokter\nKlinik Melati Depok\ndr. Rina Sari",
                                         font=font, fill="black")
    buffer = io.BytesIO()
    image.save(buffer, kind)
    fake_connection(monkeypatch, headers={"Content-Type": mime}, body=buffer.getvalue())
    page = sources.read_public_page(URL, allowed_domains=["clinic.example.org"], timeout=10)
    assert page["status"] == "read"
    assert page["schedule_pages"][0]["method"] == method
    assert "Rina Sari" in page["schedule_pages"][0]["text"]


@pytest.mark.parametrize("mime,body,status", [
    ("image/jpeg", b"<html>dr. Rina Sari</html>", "source_decode_error"),
    ("application/pdf", b"invalid", "source_decode_error"),
    ("image/png", b"x" * 2_000_001, "source_too_large"),
    ("image/svg+xml", b"<svg/>", "unsupported_content"),
])
def test_invalid_schedule_is_not_evidence(monkeypatch, mime, body, status):
    fake_connection(monkeypatch, headers={"Content-Type": mime}, body=body)
    assert sources.read_public_page(URL, allowed_domains=["clinic.example.org"])["status"] == status


@pytest.mark.parametrize("parts,expected", [
    (["Jadwal Dokter\nKlinik Harapan Cibubur Depok\ndr. Budi Santoso"], "affiliation_indication"),
    (["Klinik Harapan Cibubur Depok", "dr. Budi Santoso"], "doctor_found_unlinked"),
    (["Klinik Harapan Cibubur Bogor\ndr. Budi Santoso"], "doctor_found_unlinked"),
    (["Klinik Harapan Cibubur Depok\nKlinik Lain\ndr. Budi Santoso"], "doctor_found_unlinked"),
    (["Klinik Harapan Cibubur Depok\ndr. Budi\ndr. Santoso"], "not_found"),
])
def test_file_evidence_preserves_page_and_location_boundaries(monkeypatch, parts, expected):
    page = {"status": "read", "url": URL, "schedule_pages": [
        {"number": n, "method": "pdf_text", "text": text} for n, text in enumerate(parts, 1)]}
    a, _, _ = adapter(monkeypatch, ([{"url": URL, "title": "Jadwal Dokter"}], None), page)
    result, _ = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == expected
    if expected != "not_found":
        record = result["matched_record"]
        assert record["source_page"] == len(parts)
        assert record["evidence_level"] == "official_page_limited"


def test_text_pdf_uses_native_layer(monkeypatch):
    content = b"BT /F1 14 Tf 30 700 Td (Jadwal Dokter Klinik Melati) Tj 0 -20 Td (dr. Rina Sari) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    body = b"%PDF-1.4\n"
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(body))
        body += b"%d 0 obj\n" % index + obj + b"\nendobj\n"
    xref = len(body)
    body += b"xref\n0 6\n0000000000 65535 f \n"
    body += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    body += b"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n%d\n%%%%EOF" % xref
    fake_connection(monkeypatch, headers={"Content-Type": "application/pdf"}, body=body)
    page = sources.read_public_page(URL, allowed_domains=["clinic.example.org"])
    assert page["schedule_pages"][0]["method"] == "pdf_text"
    assert "Rina Sari" in page["schedule_pages"][0]["text"]


def test_server_roster_follows_schedule_file_without_promoting_ocr(monkeypatch):
    home = "https://clinic.example.org/jadwal"
    url = home + "-dokter.png"
    def reader(target, **kwargs):
        if target == home:
            return {"url": home, "status": "read", "links": [{"href": url, "label": "Jadwal Dokter"}]}
        assert target == url
        return {"url": url, "status": "read", "schedule_pages": [
            {"method": "image_ocr", "number": 1, "text": f"{FACILITY} Depok\n{DOCTOR}"}]}
    a = WebSearchAdapter("https://search.example.org", official_sources={"clinic.example.org": (FACILITY,)},
                         official_rosters={"clinic.example.org": ("/jadwal",)}, page_reader=reader)
    monkeypatch.setattr(a, "_fetch_search_results", lambda *args, **kwargs: ([], None))
    result, _ = a.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "affiliation_indication"
    assert result["matched_record"]["source_url"] == url
    assert result["matched_record"]["evidence_structure"] == "image_ocr"


@pytest.mark.parametrize("change", [
    {}, {"location_status": "unknown"},
    {"location_status": "conflict"}, {"specialty_status": "conflict"},
    {"source_stale": True}, {"facility_matched": False},
])
def test_web_indication_stays_partial_until_official_evidence(change):
    record = {"matched_snippet": TEXT, "facility_matched": True, "location_status": "matched", **change}
    result = doctor_assessment({"doctor_lookup_status": "affiliation_indication",
                                "doctor_matched_record": record}, DOCTOR, FACILITY)
    assert result["status"] == "partial" and result["confidence"] == 75
    assert result["points"] == 3 and result["lookup_status"] == "affiliation_indication"
    assert result["assessment"] == "Indikasi keterkaitan di web"
