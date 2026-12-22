"""Public doctor reference regressions; no patient or HR document fixtures."""
import pytest

from medika.directory import (
    WebSearchAdapter, _doctor_record, _equivalent_facility_aliases,
    _official_doctor_domains, extract_doctor_core_tokens,
)
from medika.doctor_sources import DEFAULT_OFFICIAL_SOURCES, FACILITY_AUTHORITY_INDEX, JAKARTA_HEALTH_INDEX, _PageText
from medika.doctors import doctor_assessment

DOCTOR = "drg. Margareth Dearesty"
FACILITY = "Rumah Sakit Bhayangkara Brimob Kelapa Dua Depok"
URL = "https://rsbrimob.com/jadwal-dokter"


def page_html(rows=None, *, cards="", footer=None, title="RS BHAYANGKARA BRIMOB", extra_headers=""):
    if rows is None:
        rows = '<tr><td>RABU</td><td>drg. Margareth Dearesty</td><td>Gigi</td></tr>'
    return f'''<html><head><title>{title}</title></head><body>
      <h1>Jadwal Dokter</h1><table><thead><tr><th>Hari Kerja</th><th>Nama Dokter</th><th>Spesialis</th>{extra_headers}</tr></thead>
      <tbody>{rows}</tbody></table>{cards}
      <div class="footer">{footer if footer is not None else 'RS BHAYANGKARA BRIMOB. Jl. Komjen Pol. M. Jasin Kelapa Dua, Cimanggis, Kota Depok.'}</div>
      </body></html>'''


def parsed_page(html, url=URL):
    parser = _PageText()
    parser.feed(html)
    return {"status": "read", "url": url, "text": parser.text(), "published": parser.published, **parser.evidence()}


def record_for(html, facility=FACILITY, city="Depok", doctor=DOCTOR):
    page = parsed_page(html)
    aliases = _equivalent_facility_aliases(facility, city, DEFAULT_OFFICIAL_SOURCES["rsbrimob.com"])
    item = {"url": page["url"], "title": page["title"], "snippet": page["text"],
            "page_title": page["title"], "headings": page["headings"], "identity_blocks": page["identity_blocks"],
            "tables": page["tables"], "cards": page["cards"]}
    return _doctor_record(item, extract_doctor_core_tokens(doctor), doctor, facility, city, "2026-12-09T08:00:00+00:00", page=True, aliases=aliases)


@pytest.mark.parametrize("facility", [FACILITY, "RS Bhayangkara Brimob", "RS Bhayangkara Brimob Depok", "RS Bhayangkara Brimob Kelapa Dua"])
def test_registered_variants_find_the_same_schedule_row(facility):
    record = record_for(page_html(), facility)
    assert record["status"] == "matched_at_facility"
    assert record["evidence_structure"] == "schedule_row"
    assert record["location_source"] == "official_page_identity"
    assert record["location_status"] == "matched"
    assert "Nama Dokter: drg. Margareth Dearesty" in record["matched_snippet"]
    assert "Kota Depok" in record["facility_context"]
    assessment = doctor_assessment({"doctor_lookup_status": record["status"], "doctor_matched_record": record}, DOCTOR, facility)
    assert assessment["points"] == 4 and "tabel jadwal" in assessment["detail"]


def test_other_doctors_in_neighboring_rows_do_not_block_or_leak_into_match():
    rows = '<tr><td>SENIN</td><td>dr. Dokter Lain, Sp.PD</td><td>Penyakit Dalam</td></tr>'
    rows += '<tr><td>RABU</td><td>drg. Margareth Dearesty</td><td>Gigi</td></tr>'
    rows += '<tr><td>KAMIS</td><td>dr. Dokter Berikutnya, Sp.JP</td><td>Jantung</td></tr>'
    record = record_for(page_html(rows))
    assert record["status"] == "matched_at_facility"
    assert "Dokter Lain" not in record["matched_snippet"]
    assert "Dokter Berikutnya" not in record["matched_snippet"]


def test_cards_are_read_individually():
    cards = '<div class="team-item"><strong>dr. Dokter Lain</strong><small>Penyakit Dalam</small></div>'
    cards += '<div class="team-item"><strong>drg. Margareth Dearesty</strong><small>Gigi</small></div>'
    record = record_for(page_html(rows="", cards=cards))
    assert record["status"] == "matched_at_facility" and record["evidence_structure"] == "doctor_card"
    assert record["matched_snippet"] == "drg. Margareth Dearesty Gigi"


def test_a_shared_card_with_different_doctor_names_is_not_attributed_to_one_doctor():
    cards = '<div class="team-item">Drg. Margareth Dearesty / Drg. Dokter Lain. Gigi</div>'
    assert record_for(page_html(rows="", cards=cards))["status"] != "matched_at_facility"


def test_repeated_academic_title_is_not_mistaken_for_a_second_doctor():
    cards = '<div class="team-item">Dr. drg. Margareth Dearesty Gigi</div>'
    assert record_for(page_html(rows="", cards=cards))["status"] == "matched_at_facility"


def test_omitted_html_cell_and_row_end_tags_preserve_roster_boundaries():
    rows = '<tr><td>SENIN<td>dr. Dokter Lain<td>Umum<tr><td>RABU<td>drg. Margareth Dearesty<td>Gigi'
    record = record_for(page_html(rows))
    assert record["status"] == "matched_at_facility"
    assert "Dokter Lain" not in record["matched_snippet"]


@pytest.mark.parametrize("city", ["Bandung", "Bogor", "Jakarta", "Depok Timur"])
def test_wrong_city_does_not_inherit_hospital_address(city):
    record = record_for(page_html(), city=city)
    assert record["status"] != "matched_at_facility"
    assert record["location_status"] == "conflict"


def test_specific_branch_is_not_replaced_with_parent_alias():
    record = record_for(page_html(), facility="RS Bhayangkara Brimob Cisalak Depok")
    assert record["status"] != "matched_at_facility"


def test_wrong_doctor_is_not_found_from_neighboring_rows():
    record = record_for(page_html(), doctor="drg. Rekaan Qxz Tidakada")
    assert record is None


def test_name_in_footer_is_not_doctor_evidence():
    record = record_for(page_html(rows='<tr><td>SENIN</td><td>dr. Dokter Lain</td><td>Umum</td></tr>',
                                  footer='RS BHAYANGKARA BRIMOB Kota Depok. drg. Margareth Dearesty'))
    assert record is None


def test_hidden_or_script_only_doctor_name_is_not_evidence():
    hidden = '<tr hidden><td>RABU</td><td>drg. Margareth Dearesty</td><td>Gigi</td></tr>'
    record = record_for(page_html(rows=hidden, cards='<script>drg. Margareth Dearesty</script>'))
    assert record is None


def test_explicit_other_hospital_in_row_overrides_page_identity():
    rows = '<tr><td>RABU</td><td>drg. Margareth Dearesty</td><td>Gigi</td><td>RS Lain</td></tr>'
    record = record_for(page_html(rows, extra_headers='<th>Rumah Sakit</th>'))
    assert record["status"] == "doctor_found_unlinked"
    assert record["facility_matched"] is False


def test_explicit_row_city_is_not_replaced_with_footer_city():
    rows = '<tr><td>RABU</td><td>drg. Margareth Dearesty</td><td>Gigi</td><td>RS Bhayangkara Brimob</td><td>Bandung</td></tr>'
    record = record_for(page_html(rows, extra_headers='<th>Rumah Sakit</th><th>Kota</th>'))
    assert record["status"] != "matched_at_facility" and record["location_status"] == "conflict"


def test_a_later_matching_row_is_not_hidden_by_an_earlier_conflicting_row():
    rows = '<tr><td>SENIN</td><td>drg. Margareth Dearesty</td><td>Gigi</td><td>RS Lain</td><td>Bandung</td></tr>'
    rows += '<tr><td>RABU</td><td>drg. Margareth Dearesty</td><td>Gigi</td><td>RS Bhayangkara Brimob</td><td>Depok</td></tr>'
    record = record_for(page_html(rows, extra_headers='<th>Rumah Sakit</th><th>Kota</th>'))
    assert record["status"] == "matched_at_facility" and "RABU" in record["matched_snippet"]


def test_historical_roster_entry_cannot_confirm_current_affiliation():
    rows = '<tr><td>RABU</td><td>drg. Margareth Dearesty</td><td>Pernah praktik di RS Bhayangkara Brimob</td></tr>'
    assert record_for(page_html(rows))["status"] != "matched_at_facility"


def test_schedule_row_cannot_inherit_a_different_hospital_site_identity():
    record = record_for(page_html(title="RS Lain", footer="RS Lain Kota Depok"))
    assert record["status"] != "matched_at_facility"


def test_parent_network_brand_does_not_confirm_a_named_branch():
    aliases = _equivalent_facility_aliases("Siloam Hospitals Lippo Village", "Tangerang", ("Siloam Hospitals",))
    assert aliases == ()
    assert _official_doctor_domains("Siloam Hospitals Lippo Village", DEFAULT_OFFICIAL_SOURCES) == ["siloamhospitals.com"]


def test_lisa_preserves_drg_and_reads_roster_even_when_snippet_omits_the_name(monkeypatch):
    calls = []
    page = parsed_page(page_html())
    adapter = WebSearchAdapter("https://search.example.org", official_rosters={}, page_reader=lambda *a, **k: page)

    def search(query, **kwargs):
        calls.append(query)
        return [{"title": "RS BHAYANGKARA BRIMOB", "snippet": "Jadwal Dokter", "url": URL}], None

    monkeypatch.setattr(adapter, "_fetch_search_results", search)
    result, note = adapter.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert note is None and result["status"] == "matched_at_facility"
    assert calls == ["site:rsbrimob.com drg margareth dearesty"]
    assert result["matched_record"]["evidence_structure"] == "schedule_row"


def test_conflicting_schedule_row_is_not_overridden_by_a_positive_search_snippet(monkeypatch):
    rows = '<tr><td>RABU</td><td>drg. Margareth Dearesty</td><td>Gigi</td><td>RS Lain</td></tr>'
    page = parsed_page(page_html(rows, extra_headers='<th>Rumah Sakit</th>'))
    adapter = WebSearchAdapter("https://search.example.org", page_reader=lambda *a, **k: page)
    monkeypatch.setattr(adapter, "_fetch_search_results", lambda *a, **k: ([{
        "title": "RS BHAYANGKARA BRIMOB", "snippet": "drg. Margareth Dearesty RS Bhayangkara Brimob Depok", "url": URL}], None))
    result, _ = adapter.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "doctor_found_unlinked"
    assert result["matched_record"]["facility_matched"] is False


def test_known_roster_is_read_before_lisa(monkeypatch):
    page = parsed_page(page_html())
    adapter = WebSearchAdapter("https://search.example.org", page_reader=lambda *a, **k: page,
        url_resolver=lambda *a, **k: pytest.fail("Known public roster should not depend on a Google redirect"))
    monkeypatch.setattr(adapter, "_fetch_search_results", lambda *a, **k: pytest.fail("Roster already confirms the doctor"))
    result, note = adapter.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert note is None and result["status"] == "matched_at_facility"
    assert result["matched_record"]["discovery_method"] == "server_official_roster"
    assert result["attempts"] == [{"provider": "official_page", "phase": "official_roster", "status": "completed"}]


def test_roster_error_is_preserved_when_a_second_official_roster_provides_evidence(monkeypatch):
    page = parsed_page(page_html())

    def reader(url, **kwargs):
        return {"status": "source_unavailable"} if url == URL else {**page, "url": url}

    adapter = WebSearchAdapter("https://search.example.org", page_reader=reader)
    monkeypatch.setattr(adapter, "_fetch_search_results", lambda *a, **k: pytest.fail("Roster already confirms the doctor"))
    result, note = adapter.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "matched_at_facility" and result["search_incomplete"] is True
    assert note == "upstream_error"


def test_lisa_fallback_after_known_roster_keeps_short_timeout(monkeypatch):
    queries = []

    def search(query, *, user_agent, timeout):
        queries.append((query, timeout))
        return [], "read_timeout"

    def reader(url, **kwargs):
        return parsed_page(page_html(rows=""), url)

    adapter = WebSearchAdapter("https://search.example.org", page_reader=reader)
    monkeypatch.setattr(adapter, "_fetch_search_results", search)

    result, note = adapter.lookup_doctor(DOCTOR, FACILITY, "Depok")

    assert result["status"] == "lookup_error" and note == "upstream_error"
    assert queries == [("site:rsbrimob.com drg margareth dearesty", 8.0)]
    assert [attempt["phase"] for attempt in result["attempts"]] == ["official_roster", "official_roster", "official_site"]


def test_unknown_roster_domains_cannot_be_selected_by_a_document(monkeypatch):
    def read(url, **kwargs):
        assert url.startswith(FACILITY_AUTHORITY_INDEX + "?search=")
        return {"status": "read", "url": url}

    adapter = WebSearchAdapter("https://search.example.org", official_sources={},
        page_reader=read,
        official_rosters={"rsbrimob.com": ("/jadwal-dokter",)})
    monkeypatch.setattr(adapter, "_fetch_search_results", lambda *a, **k: ([], None))
    result, _ = adapter.lookup_doctor(DOCTOR, FACILITY, "Depok")
    assert result["status"] == "not_found"


def test_roster_matching_also_works_for_another_server_registered_facility():
    parser = _PageText()
    parser.feed('''<title>Klinik Harapan Cibubur</title><h1>Jadwal Dokter</h1>
        <table><tr><th>Nama Dokter</th><th>Poli</th></tr>
        <tr><td>dr. Dokter Lain</td><td>Umum</td></tr>
        <tr><td>dr. Budi Santoso</td><td>Umum</td></tr></table>
        <footer>Klinik Harapan Cibubur, Kota Depok</footer>''')
    metadata = parser.evidence()
    item = {"url": "https://clinic.example.org/jadwal", "title": metadata["title"], "page_title": metadata["title"],
            "snippet": parser.text(), **{k: metadata[k] for k in ("headings", "identity_blocks", "tables", "cards")}}
    record = _doctor_record(item, ["budi", "santoso"], "dr. Budi Santoso", "Klinik Harapan Cibubur", "Depok", "2026-12-09T08:00:00+00:00", page=True, aliases=("Klinik Harapan Cibubur",))
    assert record["status"] == "matched_at_facility"
    assert "Dokter Lain" not in record["matched_snippet"]


def puskesmas_lookup(monkeypatch, roster, address, *, url="https://puskesmasmelati.jakarta.go.id/jadwal-dokter.php",
                     facility="Puskesmas Kec. Melati", city="Jakarta Utara", doctor="dr. Intan Rahmawati"):
    html = f"<title>Puskesmas Melati</title><h1>Jadwal Dokter</h1>{roster}{address}"
    page = parsed_page(html, url)
    adapter = WebSearchAdapter("https://search.example.org", official_sources={}, page_reader=lambda *a, **k: page)
    monkeypatch.setattr(adapter, "_fetch_search_results", lambda *a, **k: ([{"title": "Jadwal Dokter", "url": url}], None))
    return adapter.lookup_doctor(doctor, facility, city)[0]


PUSKESMAS_CARD = '<div class="doctor-item-card is-general"><h3>dr. Intan Rahmawati</h3><p>Dokter Umum</p></div>'
PUSKESMAS_CONTACT = '<section id="kontak"><h2>Hubungi Kami</h2><p>Jalan Melati, Kota Jakarta Utara</p></section>'
PUSKESMAS_FOOTER = '<footer><div><strong>Alamat Kantor:</strong><br>Jl. Melati, Kota Jakarta Utara</div></footer>'
PUSKESMAS_TABLE = '<table><tr><th>Dokter</th><th>Jadwal</th></tr><tr><td>dr. Intan Rahmawati</td><td>Rabu</td></tr></table>'


@pytest.mark.parametrize("roster,contact,facility,structure", [
    (PUSKESMAS_CARD, PUSKESMAS_FOOTER, "Puskesmas Kec. Melati", "doctor_card"),
    (PUSKESMAS_TABLE, PUSKESMAS_CONTACT, "Puskesmas Kecamatan Melati", "schedule_row"),
])
def test_puskesmas_roster_uses_the_dedicated_sites_address(monkeypatch, roster, contact, facility, structure):
    roster += '<div class="doctor-item-card"><h3>dr. Andi Wijaya</h3><p>Dokter Umum</p></div>'
    result = puskesmas_lookup(monkeypatch, roster, contact, facility=facility)

    assert result["status"] == "matched_at_facility"
    record = result["matched_record"]
    assert record["evidence_structure"] == structure and record["location_source"] == "official_page_identity"
    assert "Kota Jakarta Utara" in record["facility_context"]
    assert "Andi Wijaya" not in record["matched_snippet"]


@pytest.mark.parametrize("kwargs,contact", [
    ({"city": "Jakarta Barat"}, PUSKESMAS_CONTACT),
    ({"facility": "Puskesmas Melati Barat"}, PUSKESMAS_CONTACT),
    ({"doctor": "dr. Intana Rahmawati"}, PUSKESMAS_CONTACT),
    ({"url": "https://dinkes.jakarta.go.id/jadwal-dokter.php"}, PUSKESMAS_CONTACT),
    ({}, PUSKESMAS_CONTACT + '<footer><p>Jl. Mawar, Kota Jakarta Barat</p></footer>'),
])
def test_puskesmas_roster_does_not_inherit_ambiguous_or_unrelated_addresses(monkeypatch, kwargs, contact):
    result = puskesmas_lookup(monkeypatch, PUSKESMAS_CARD, contact, **kwargs)

    assert result["status"] != "matched_at_facility"


@pytest.mark.parametrize("contact", [
    "", PUSKESMAS_CONTACT.replace('<p>', '<p hidden>'), PUSKESMAS_CONTACT.replace('id="kontak"', 'id="berita"'),
])
def test_dedicated_puskesmas_roster_matches_without_a_visible_address(monkeypatch, contact):
    result = puskesmas_lookup(monkeypatch, PUSKESMAS_CARD, contact)

    assert result["status"] == "matched_at_facility"
    assert result["matched_record"]["location_status"] == "unknown"


def test_explicit_puskesmas_branch_in_row_overrides_the_contact_address(monkeypatch):
    roster = PUSKESMAS_TABLE.replace("</th></tr>", "</th><th>Cabang</th></tr>").replace(
        "</td></tr>", "</td><td>Puskesmas Melati Barat</td></tr>"
    )
    result = puskesmas_lookup(monkeypatch, roster, PUSKESMAS_CONTACT)

    assert result["status"] == "doctor_found_unlinked"


def test_ambiguous_puskesmas_branch_in_card_cannot_inherit_contact_city(monkeypatch):
    roster = PUSKESMAS_CARD.replace("Dokter Umum", "Dokter Umum Puskesmas Melati Barat")
    result = puskesmas_lookup(monkeypatch, roster, PUSKESMAS_CONTACT)

    assert result["status"] != "matched_at_facility"
    assert result["matched_record"]["location_status"] == "unknown"


def test_lisa_domain_lead_can_find_the_schedule_through_official_navigation(monkeypatch):
    host = "puskesmasmelati.jakarta.go.id"
    home = f"https://{host}/"
    url = f"{home}jadwal-dokter.php"
    roster = parsed_page(f"<title>Puskesmas Melati</title><h1>Jadwal Dokter</h1>{PUSKESMAS_CARD}{PUSKESMAS_FOOTER}", url)
    homepage = parsed_page('<title>Puskesmas Melati</title><nav>'
                           '<a hidden href="/dokter">Dokter Tersembunyi</a>'
                           '<a href="https://dinkes.jakarta.go.id/jadwal-dokter.php">Jadwal Lain</a>'
                           '<a href="/jadwal-dokter.php">Daftar dan Jadwal Dokter</a></nav>', home)
    pages = []
    queries = []

    def read(url, *, allowed_domains, **kwargs):
        assert allowed_domains == [host]
        pages.append(url)
        return {home: homepage, roster["url"]: roster}[url]

    def search(query, **kwargs):
        queries.append(query)
        return [{"title": "Puskesmas Melati", "domain": host, "url": "https://www.google.com/goto?url=opaque"}], None

    adapter = WebSearchAdapter("https://search.example.org", official_sources={}, page_reader=read,
                               url_resolver=lambda *a, **k: None)
    monkeypatch.setattr(adapter, "_fetch_search_results", search)
    result, note = adapter.lookup_doctor("dr. Intan Rahmawati", "Puskesmas Kec. Melati", "Jakarta Utara")

    assert note is None and result["status"] == "matched_at_facility"
    assert result["matched_record"]["source_url"] == url
    assert result["matched_record"]["discovery_method"] == "government_roster_link"
    assert pages == [home, url]
    assert queries == ['site:go.id "Puskesmas Melati" "jadwal dokter"']


@pytest.mark.parametrize("city,expected", [("Jakarta Utara", "matched_at_facility"), ("Jakarta Barat", "lookup_error")])
def test_jakarta_index_recovers_the_local_puskesmas_when_lisa_times_out(monkeypatch, city, expected):
    home = "https://puskesmasmelati.jakarta.go.id/"
    url = f"{home}jadwal-dokter.php"
    listing = parsed_page(f'''<table><tr><th>Unit Kerja</th><th>Alamat</th><th>Website Unit Kerja</th></tr>
        <tr><td>Puskesmas Melati</td><td>Jl. Melati, Kota Jakarta Utara</td><td>{home}</td></tr></table>''',
        JAKARTA_HEALTH_INDEX)
    homepage = parsed_page('<nav><a href="/jadwal-dokter.php">Jadwal Dokter</a></nav>', home)
    roster = parsed_page(f"<title>Puskesmas Melati</title><h1>Jadwal Dokter</h1>{PUSKESMAS_CARD}{PUSKESMAS_FOOTER}", url)
    opened = []

    def read(url, **kwargs):
        opened.append(url)
        return {JAKARTA_HEALTH_INDEX: listing, home: homepage, roster["url"]: roster}[url]

    adapter = WebSearchAdapter("https://search.example.org", official_sources={}, page_reader=read)
    monkeypatch.setattr(adapter, "_fetch_search_results", lambda *a, **k: ([], "upstream_error"))
    result, note = adapter.lookup_doctor("dr. Intan Rahmawati", "Puskesmas Kec. Melati", city)

    assert note == "upstream_error" and result["status"] == expected
    assert opened == ([JAKARTA_HEALTH_INDEX, home, url] if city == "Jakarta Utara" else [JAKARTA_HEALTH_INDEX])
