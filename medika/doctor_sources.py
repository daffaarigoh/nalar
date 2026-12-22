"""Bounded reading of public doctor references; never follows document URLs.

Official attribution comes from the server registry, government health pages,
or a government facility profile linking to the facility website.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

from .roster_files import FORMATS, read_schedule

DEFAULT_OFFICIAL_SOURCES = {
    "rscm.co.id": ("RSCM", "RSUPN Dr. Cipto Mangunkusumo"),
    "siloamhospitals.com": ("Siloam Hospitals",),
    "rsbrimob.com": ("RS Bhayangkara Brimob", "Rumah Sakit Bhayangkara Brimob Kelapa Dua Depok"),
}
# Branch-specific schedules reviewed against the public facility directory.
# Exact city + facility required. Never use a doctor's name as a route.
BRANCH_ROSTERS = {
    "puskesmaskoja.jakarta.go.id": ("Puskesmas Koja", "Jakarta Utara", "/jadwal-dokter.php"),
    "puskesmasrawangpasariv.asahankab.go.id": ("Puskesmas Rawang Pasar IV", "Kabupaten Asahan", "/"),
    "klinikmediccentre.com": ("Klinik Pratama Medic Centre", "Kabupaten Karimun", "/klinik-pratama/"),
    "bidakaramedical.co.id": ("Klinik Pratama Bidakara Medical Center Bandung", "Bandung",
                              "/klinik/klinik-pratama-bidakara-medical-center-bandung"),
}
DEFAULT_OFFICIAL_SOURCES.update({host: (name,) for host, (name, _, _) in BRANCH_ROSTERS.items()})
# Public directory entry points, owned by server configuration rather than a
# document/search result. These routes apply to every doctor, not a name list.
DEFAULT_OFFICIAL_ROSTERS = {"rsbrimob.com": ("/jadwal-dokter", "/dokter")}
DEFAULT_OFFICIAL_ROSTERS.update({host: (path,) for host, (_, _, path) in BRANCH_ROSTERS.items()})
MAX_PAGE_BYTES = 512_000
FACILITY_AUTHORITY_DOMAIN = "keslan.kemkes.go.id"
FACILITY_AUTHORITY_INDEX = f"https://{FACILITY_AUTHORITY_DOMAIN}/Wisatamedis"
JAKARTA_HEALTH_INDEX = "https://ppid-dinkes.jakarta.go.id/alamat-ukpd-upt"
_FACILITY_PROFILE = re.compile(r"/(?:rumahsakit/profile|wisatamedis/detail)/[a-z0-9_-]+/?", re.I)
_GOVERNMENT_ROSTER = re.compile(r"(?:^|/)(?:jadwal[-_]dokter|daftar[-_]dokter|dokter|doctor-schedules?)(?:\.[a-z]+)?/?$", re.I)
_ROSTER_LABEL = re.compile(
    r"\b(?:(?:cari|daftar|jadwal|pilih)(?:\s+(?:dan|praktik|praktek))*\s+dokter|"
    r"dokter\s+kami|(?:tim|tenaga)\s+medis|our\s+doctors|doctors?\s+schedules?)\b", re.I,
)
_GOVERNMENT_FACILITY = re.compile(r"(?:puskesmas|pusk-|pkm[-a-z]|rsud|rsup)", re.I)
_WEBSITE_LABEL = re.compile(r"(?:kunjungi\s+)?(?:website|situs)(?:\s+resmi)?", re.I)


def official_sources_from_env(value: str) -> dict[str, tuple[str, ...]]:
    registry = dict(DEFAULT_OFFICIAL_SOURCES)
    if not value.strip():
        return registry
    extra = json.loads(value)
    if not isinstance(extra, dict):
        raise ValueError("Official doctor sources must map domains to facility aliases")
    for domain, aliases in extra.items():
        if (not isinstance(domain, str) or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain)
                or not isinstance(aliases, list) or not aliases
                or not all(isinstance(a, str) and 2 <= len(a.strip()) <= 200 for a in aliases)):
            raise ValueError("Invalid official doctor source configuration")
        registry[domain] = tuple(a.strip() for a in aliases)
    return registry


def official_rosters_from_env(value: str, sources: dict) -> dict[str, tuple[str, ...]]:
    """Allow only static paths on explicitly registered public hosts."""
    rosters = dict(DEFAULT_OFFICIAL_ROSTERS)
    if not value.strip():
        return rosters
    extra = json.loads(value)
    if not isinstance(extra, dict):
        raise ValueError("Official rosters must map domains to paths")
    for domain, paths in extra.items():
        if (domain not in sources or not isinstance(paths, list) or not 1 <= len(paths) <= 2
                or any(not isinstance(path, str) or not re.fullmatch(r"/[a-zA-Z0-9._/-]{0,255}", path)
                       or "//" in path or any(part in {".", ".."} for part in path.split("/"))
                       for path in paths)):
            raise ValueError("Invalid official schedule host or path")
        rosters[domain] = tuple(paths)
    return rosters


def source_url(value: object) -> str | None:
    """Return an HTTP(S) public-looking URL; unwrap only explicit Google targets.

    This is suitable for display. The page reader additionally resolves and pins
    public IPs before making any connection (including each redirect).
    """
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 32 for c in value):
        return None
    try:
        url = urlsplit(value.strip())
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password
                or url.port not in {None, 80, 443}):
            return None
        host = url.hostname.casefold().rstrip(".")
        if host in {"google.com", "www.google.com"} and url.path in {"/url", "/goto"}:
            params = parse_qs(url.query)
            target = (params.get("url") or params.get("q") or [""])[0]
            return source_url(target) if target.startswith(("https://", "http://")) and "google.com" not in (urlsplit(target).hostname or "") else None
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")) or "." not in host:
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass
        return urlunsplit((url.scheme, url.netloc, url.path or "/", url.query, ""))
    except (ValueError, TypeError):
        return None


def official_domain(url: str | None, domains: list[str]) -> str | None:
    host = (urlsplit(url).hostname or "").casefold() if url else ""
    return next((d for d in domains if host == d or host.endswith("." + d)), None)


def government_doctor_domain(url: str | None) -> str | None:
    parsed = urlsplit(url or "")
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not host.endswith(".go.id"):
        return None
    if host == "rs.kemkes.go.id" and re.match(r"/(?:(?:id|en)/)?doctors/", parsed.path):
        return host
    if _GOVERNMENT_FACILITY.match(host.split(".", 1)[0]):
        return host
    return host if _GOVERNMENT_ROSTER.search(parsed.path) else None


def is_facility_authority_profile(url: str | None) -> bool:
    parsed = urlsplit(url or "")
    return (parsed.scheme == "https" and parsed.hostname == FACILITY_AUTHORITY_DOMAIN
            and bool(_FACILITY_PROFILE.fullmatch(parsed.path)))


def facility_website_urls(page: dict) -> dict[str, str]:
    """Read only explicitly labelled website links in a facility profile."""
    websites = {}
    for link in page.get("links", []):
        try:
            href = urljoin(page["url"], link["href"])
        except ValueError:
            continue
        url = source_url(href)
        label = link["label"].strip()
        if not url or not url.startswith("https://") or urlsplit(url).hostname != urlsplit(href).hostname:
            continue
        if _WEBSITE_LABEL.fullmatch(label) or source_url(label) == url:
            websites.setdefault(urlsplit(url).hostname.removeprefix("www."), url)
    return websites


def public_doctor_search_url(page: dict, doctor_tokens: list[str]) -> str | None:
    """Use only a published same-origin GET form, sending the doctor's name."""
    origin = source_url(page.get("url"))
    if page.get("status") != "read" or not origin:
        return None
    site = urlsplit(origin)
    for action in page.get("public_search_actions", []):
        try:
            target = urlsplit(source_url(urljoin(origin, action)) or "")
        except ValueError:
            continue
        if (target.scheme == "https" and target.netloc == site.netloc and target.path == "/" and not target.query):
            return urlunsplit(target._replace(query=urlencode({"s": " ".join(doctor_tokens)})))
    return None


def is_doctor_roster_link(url: str | None, label: str = "") -> bool:
    path = urlsplit(url or "").path
    return bool(_GOVERNMENT_ROSTER.search(path) or _ROSTER_LABEL.search(label)
                or _ROSTER_LABEL.search(re.sub(r"[-_/]+", " ", path)))


def linked_doctor_rosters(page: dict) -> list[str]:
    """Find links published on an already approved page that stay on its HTTPS origin."""
    base = source_url(page.get("url"))
    if not base or page.get("status") != "read":
        return []
    origin = urlsplit(base)
    rosters = []
    for link in [*page.get("navigation_links", []), *page.get("links", [])]:
        try:
            url = source_url(urljoin(base, link["href"]))
        except ValueError:
            continue
        target = urlsplit(url or "")
        if (target.scheme == "https" and target.netloc == origin.netloc and url != base and url not in rosters
                and is_doctor_roster_link(url, link.get("label", ""))):
            rosters.append(url)
    return rosters


class _PageText(HTMLParser):
    """Keep roster rows/cards separate from the hospital's page identity.

    Names in headers/footers cannot become doctor evidence. Those sections may
    establish hospital/address context only on a server-approved official site.
    """
    _SKIP = {"script", "style", "aside", "form", "noscript", "svg", "template", "iframe", "object"}
    _VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    _CARDS = {"card", "doctor-card", "dokter-card", "physician-card", "doctor-item", "doctor-item-card", "dokter-item", "team-item"}
    _CONTACT_IDS = {"contact", "kontak", "hubungi-kami"}
    _STREET_ADDRESS = re.compile(r"^(?:(?:alamat(?: kantor)?|lokasi)\s*:?\s+)?(?:jl\.?|jalan)\s+", re.I)

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.parts: list[str] = []
        self.published: str | None = None
        self.title = ""
        self.headings = []
        self.identity = []
        self.tables = []
        self.cards = []
        self.contact_addresses = []
        self.links = []
        self.navigation_links = []
        self.public_search_actions = []
        self.nodes = 0

    @staticmethod
    def _clean(parts):
        return re.sub(r"\s+", " ", " ".join(parts)).strip()

    def handle_starttag(self, tag, attrs):
        # Browsers implicitly close omitted row/cell end tags in HTML tables.
        boundary_roles = {"row", "table"} if tag == "tr" else {"cell", "row", "table"}
        if tag in {"tr", "td", "th"}:
            boundary = next((f for f in reversed(self.stack) if f["role"] in boundary_roles), None)
            if boundary and boundary["role"] == ("row" if tag == "tr" else "cell"):
                self.handle_endtag(boundary["tag"])
        self.nodes += 1
        if self.nodes > 30_000 or len(self.stack) > 100:
            raise ValueError("Source HTML exceeds parsing limits")
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        identity_element = tag in {"header", "footer", "address"} or bool(classes & {"header", "footer", "site-header", "site-footer"})
        if tag == "meta" and attrs.get("property") in {"article:published_time", "article:modified_time"}:
            value = attrs.get("content") or ""
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T.*)?", value):
                self.published = value[:10]
        parent = self.stack[-1] if self.stack else {}
        hidden = bool(parent.get("hidden") or tag in self._SKIP or "hidden" in attrs or "d-none" in classes
                      or attrs.get("aria-hidden") == "true"
                      or re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", attrs.get("style") or "", re.I))
        navigation = bool(parent.get("navigation") or tag == "nav")
        muted = bool(parent.get("muted") or hidden or identity_element or navigation)
        if not muted and tag in {"p", "div", "section", "li", "tr", "h1", "h2", "h3", "br"}:
            self.parts.append("\n")
        if (tag == "input" and attrs.get("name") == "s" and attrs.get("type", "text") in {"text", "search"}
                and "disabled" not in attrs and len(self.public_search_actions) < 5):
            form = next((entry for entry in reversed(self.stack) if entry["tag"] == "form"), {})
            action = form.get("public_search_action")
            if action and action not in self.public_search_actions:
                self.public_search_actions.append(action)
        if tag == "img" and not muted and attrs.get("src") and len(self.links) < 100:
            label = attrs.get("alt") or attrs.get("title") or ""
            if is_doctor_roster_link(attrs["src"], label):
                self.links.append({"href": attrs["src"][:2048], "label": label[:200]})
        if tag in self._VOID:
            return
        role = ("identity" if identity_element else "title" if tag == "title"
                else "heading" if tag in {"h1", "h2", "h3"} else "table" if tag == "table"
                else "row" if tag == "tr" else "cell" if tag in {"td", "th"}
                else "card" if tag in {"article", "li"} or classes & self._CARDS else "")
        contact = (parent.get("contact") or tag in {"footer", "address"}
                   or (attrs.get("id") or "").casefold() in self._CONTACT_IDS)
        address_candidate = contact and not navigation and tag in {"address", "div", "p", "li"}
        frame = {"tag": tag, "role": role, "parts": [], "hidden": hidden, "muted": muted,
                 "contact": contact, "address_candidate": address_candidate, "navigation": navigation}
        if (tag == "form" and not parent.get("hidden") and (attrs.get("method") or "get").casefold() == "get"
                and attrs.get("action")):
            frame["public_search_action"] = attrs["action"][:2048]
        if tag == "a" and not hidden and (navigation or not muted) and attrs.get("href"):
            frame["role"] = "navigation_link" if navigation else "link"
            frame["href"] = attrs["href"]
        if role == "table":
            frame["table"] = {"headers": [], "rows": []}
        elif role == "row":
            frame["cells"] = []
            frame["headers"] = False
        self.stack.append(frame)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self._VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        index = next((i for i in range(len(self.stack)-1, -1, -1) if self.stack[i]["tag"] == tag), None)
        if index is None:
            return
        while len(self.stack) > index:
            frame = self.stack.pop()
            role = frame["role"]
            text = self._clean(frame["parts"])
            if not frame["hidden"]:
                if (frame["address_candidate"] and not frame.get("address_child") and len(text) <= 350
                        and self._STREET_ADDRESS.match(text)):
                    if text not in self.contact_addresses and len(self.contact_addresses) < 12:
                        self.contact_addresses.append(text)
                    for parent in self.stack:
                        parent["address_child"] = True
                if role == "title":
                    self.title = text[:240]
                elif role == "identity" and text:
                    self.identity.append(text[:5000])
                elif role == "navigation_link" and text and len(self.navigation_links) < 120:
                    self.navigation_links.append({"href": frame["href"][:2048], "label": text[:240]})
                elif not frame["muted"]:
                    if role == "heading" and text:
                        self.headings.append(text[:240])
                    elif role == "link" and text and len(self.links) < 200:
                        link = {"href": frame["href"][:2048], "label": text[:2048]}
                        if self.headings:
                            link["heading"] = self.headings[-1]
                        self.links.append(link)
                    elif role == "card" and text and len(self.cards) < 1000:
                        self.cards.append(text[:2000])
                    elif role == "cell":
                        row = next((f for f in reversed(self.stack) if f["role"] == "row"), None)
                        if row is not None:
                            row["cells"].append(text[:600])
                            row["headers"] |= frame["tag"] == "th"
                    elif role == "row":
                        table = next((f["table"] for f in reversed(self.stack) if f["role"] == "table"), None)
                        if table is not None and frame["cells"]:
                            if frame["headers"]:
                                table["headers"] = frame["cells"]
                            elif len(table["rows"]) < 1000:
                                table["rows"].append(frame["cells"])
                    elif role == "table":
                        self.tables.append(frame["table"])
            if not frame["muted"] and frame["tag"] in {"p", "div", "section", "li", "tr", "h1", "h2", "h3"}:
                self.parts.append("\n")

    def handle_data(self, data):
        parent = self.stack[-1] if self.stack else {}
        if not parent.get("muted"):
            self.parts.append(data + " ")
        if not parent.get("hidden"):
            for frame in self.stack:
                if frame["hidden"]:
                    continue
                if parent.get("navigation"):
                    if frame["role"] == "navigation_link":
                        frame["parts"].append(data)
                elif frame["address_candidate"] or (
                    frame["role"] and (frame["role"] in {"identity", "title"} or not parent.get("muted"))
                ):
                    frame["parts"].append(data)

    def text(self):
        return "\n".join(line for raw in "".join(self.parts).splitlines()
                         if (line := re.sub(r"\s+", " ", raw).strip()))[:100_000]

    def evidence(self):
        return {"title": self.title, "headings": self.headings[:30], "identity_blocks": self.identity[:12],
                "tables": self.tables[:20], "cards": self.cards[:1000], "links": self.links,
                "contact_addresses": self.contact_addresses, "navigation_links": self.navigation_links,
                "public_search_actions": self.public_search_actions}


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


def _public_addresses(host: str) -> list[str]:
    addresses = [row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
        raise ValueError("Non-public source address")
    return addresses


def resolve_google_url(value: object, *, timeout: float = 2.0) -> str | None:
    """Resolve Lisa's opaque Google redirect without requesting the destination."""
    if not isinstance(value, str) or len(value) > 4096:
        return None
    conn = None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or parsed.hostname not in {"www.google.com", "google.com"}
                or parsed.path not in {"/goto", "/url"} or parsed.username or parsed.password
                or parsed.port not in {None, 443}):
            return None
        addresses = _public_addresses(parsed.hostname)
        conn = _PinnedHTTPSConnection(parsed.hostname, addresses[0], timeout)
        conn.request("GET", urlunsplit(("", "", parsed.path, parsed.query, "")),
                     headers={"User-Agent": "MedikaDoctorEvidence/1.0"})
        response = conn.getresponse()
        if response.status in {301, 302, 303, 307, 308}:
            return source_url(response.getheader("Location", ""))
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        if conn is not None:
            conn.close()
    return None


def read_public_page(url: str, *, timeout: float = 4.0, allowed_domains: list[str]) -> dict:
    """HTTPS only, pinned public DNS, verified TLS, bounded body/time/redirects.

    Only server-approved source domains may be fetched. Private or mixed DNS
    answers fail closed. Redirects are revalidated and cannot escape the registry.
    """
    deadline = time.monotonic() + timeout
    current = source_url(url)
    for _ in range(3):
        if (not current or urlsplit(current).scheme != "https" or urlsplit(current).port not in {None, 443}
                or not official_domain(current, allowed_domains)):
            return {"status": "unsafe_source"}
        parsed = urlsplit(current)
        conn = None
        try:
            ips = _public_addresses(parsed.hostname)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"status": "source_timeout"}
            conn = _PinnedHTTPSConnection(parsed.hostname, ips[0], remaining)
            target = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
            conn.request("GET", target, headers={"User-Agent": "MedikaDoctorEvidence/1.0", "Accept": "text/html, application/pdf, image/png, image/jpeg, image/webp", "Accept-Encoding": "identity"})
            response = conn.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                current = source_url(urljoin(current, response.getheader("Location", "")))
                continue
            if response.status != 200:
                return {"status": "source_unavailable"}
            mime = response.getheader("Content-Type", "").partition(";")[0].strip().casefold()
            if mime != "text/html" and mime not in FORMATS:
                return {"status": "unsupported_content"}
            limit = MAX_PAGE_BYTES if mime == "text/html" else 2_000_000
            body = bytearray()
            while len(body) <= limit:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"status": "source_timeout"}
                if conn.sock:
                    conn.sock.settimeout(remaining)
                chunk = response.read1(min(16384, limit + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
            if len(body) > limit:
                return {"status": "source_too_large"}
            if mime in FORMATS:
                return {**read_schedule(bytes(body), mime, deadline - time.monotonic()), "url": current}
            parser = _PageText()
            parser.feed(body.decode("utf-8", errors="replace"))
            return {"status": "read", "url": current, "text": parser.text(), "published": parser.published, **parser.evidence()}
        except (OSError, ValueError, http.client.HTTPException):
            return {"status": "source_unavailable"}
        finally:
            if conn is not None:
                conn.close()
    return {"status": "too_many_redirects"}
