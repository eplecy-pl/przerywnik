from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.request import HTTPRedirectHandler


APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from breakkeeper.brand_profile import HEX_COLOR_RE, sanitize_remote_brand_payload  # noqa: E402
from breakkeeper.feed_client import ALLOWED_TONES, has_markup  # noqa: E402
from breakkeeper.networking import (  # noqa: E402
    DOWNLOAD_CONTENT_TYPES,
    JSON_CONTENT_TYPES,
    is_allowed_url,
    open_allowed_https,
    response_content_type,
    system_ssl_context,
)
from breakkeeper.update_checker import UpdateChecker, valid_version  # noqa: E402


USER_AGENT = "Przerywnik/ReleaseContract/1.0"
DOMAINS = ("eplecy.pl", "oferta.eplecy.pl")
SURFACE_LIMITS = {"feed": 256_000, "brand": 128_000, "update": 128_000}
HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
MAX_LANDING_BYTES = 1_000_000
MAX_ARTIFACT_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class SurfaceResult:
    domain: str
    surface: str
    url: str
    ok: bool
    status: int | None
    content_type: str
    bytes_read: int
    elapsed_ms: int
    detail: str
    final_url: str = ""
    sha256: str = ""


class LandingParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.canonical = ""
        self.robots = ""
        self.links: list[str] = []
        self._in_title = False
        self.title_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.casefold(): str(value or "") for key, value in attrs}
        if tag.casefold() == "title":
            self._in_title = True
        if tag.casefold() == "link" and "canonical" in values.get("rel", "").casefold():
            self.canonical = values.get("href", "").strip()
        if tag.casefold() == "meta" and values.get("name", "").casefold() == "robots":
            self.robots = values.get("content", "").casefold()
        if tag.casefold() == "a" and values.get("href"):
            self.links.append(values["href"].strip())

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)

    @property
    def title(self) -> str:
        return " ".join(" ".join(self.title_parts).split())


def _iso_date(value: Any) -> dt.date | None:
    if value in (None, ""):
        return None
    try:
        return dt.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def validate_feed(payload: Any, allowed_domains: list[str]) -> str:
    if not isinstance(payload, dict) or not isinstance(payload.get("campaigns"), list):
        return "Feed musi być obiektem z listą campaigns."
    for campaign_index, campaign in enumerate(payload["campaigns"]):
        if not isinstance(campaign, dict) or not str(campaign.get("id", "")).strip():
            return f"campaigns[{campaign_index}] nie ma poprawnego id."
        start = _iso_date(campaign.get("start_at") or campaign.get("active_from"))
        end = _iso_date(campaign.get("end_at") or campaign.get("active_to"))
        if (campaign.get("start_at") or campaign.get("active_from")) and start is None:
            return f"campaigns[{campaign_index}] ma niepoprawną datę początkową."
        if (campaign.get("end_at") or campaign.get("active_to")) and end is None:
            return f"campaigns[{campaign_index}] ma niepoprawną datę końcową."
        if start and end and start > end:
            return f"campaigns[{campaign_index}] ma odwrócony zakres dat."
        records = campaign.get("items", campaign.get("quotes", []))
        if not isinstance(records, list):
            return f"campaigns[{campaign_index}].items musi być listą."
        for item_index, item in enumerate(records):
            if not isinstance(item, dict):
                return f"campaigns[{campaign_index}].items[{item_index}] nie jest obiektem."
            title = str(item.get("title", "")).strip()
            body = str(item.get("body") or item.get("text") or "").strip()
            cta = str(item.get("cta_text") or item.get("action_text") or "").strip()
            url = str(item.get("url") or item.get("action_link") or "").strip()
            if not body or len(body) > 420 or len(title) > 90 or len(cta) > 70:
                return f"campaigns[{campaign_index}].items[{item_index}] przekracza limity tekstu."
            if has_markup(body) or has_markup(title) or has_markup(cta):
                return f"campaigns[{campaign_index}].items[{item_index}] zawiera markup."
            if not is_allowed_url(url, allowed_domains):
                return f"campaigns[{campaign_index}].items[{item_index}] ma niedozwolony URL."
            tones = item.get("tones", ["balanced"])
            if not isinstance(tones, list) or not tones or any(str(tone).strip().lower() not in ALLOWED_TONES for tone in tones):
                return f"campaigns[{campaign_index}].items[{item_index}] ma niedozwolony ton."
    return ""


def validate_brand(payload: Any, allowed_domains: list[str]) -> str:
    required = {
        "app_name",
        "app_version",
        "brand_name",
        "domain",
        "homepage_url",
        "project_url",
        "colors",
        "copy",
    }
    if not isinstance(payload, dict) or not required.issubset(payload):
        return "Profil marki nie zawiera pełnego zestawu wymaganych pól."
    if not valid_version(str(payload.get("app_version", ""))):
        return "app_version nie jest poprawnym SemVer."
    if sanitize_remote_brand_payload(payload, allowed_domains) is None:
        return "Profil marki zawiera niedozwolony URL albo ścieżkę pliku."
    colors = payload.get("colors")
    if not isinstance(colors, dict) or not colors or any(not HEX_COLOR_RE.fullmatch(str(value).strip()) for value in colors.values()):
        return "Profil marki zawiera niepoprawny kolor."
    copy = payload.get("copy")
    if not isinstance(copy, dict) or any(not isinstance(value, str) or len(value.strip()) > 360 for value in copy.values()):
        return "Profil marki zawiera niepoprawne teksty."
    return ""


def validate_update(
    payload: Any,
    allowed_domains: list[str],
    *,
    require_installer: bool,
) -> tuple[str, Any | None]:
    required = {
        "schema_version",
        "release_pack_id",
        "version",
        "platform",
        "channel",
        "published_at",
        "severity",
        "release_notes",
        "download_url",
        "sha256",
        "min_supported_version",
        "package_type",
    }
    if not isinstance(payload, dict) or not required.issubset(payload):
        return "Manifest nie zawiera pełnego zestawu wymaganych pól.", None
    if payload.get("schema_version") != 1:
        return "Manifest ma nieobsługiwaną wersję schematu.", None
    release_pack_id = str(payload.get("release_pack_id", "")).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{5,127}", release_pack_id):
        return "Manifest ma niepoprawny identyfikator paczki release.", None
    if str(payload.get("platform", "")).strip() != "windows-x64":
        return "Manifest nie wskazuje obsługiwanej platformy windows-x64.", None
    if str(payload.get("channel", "")).strip().lower() not in {"stable", "beta"}:
        return "Manifest ma niepoprawny kanał.", None
    if str(payload.get("severity", "")).strip().lower() not in {"optional", "recommended", "critical"}:
        return "Manifest ma niepoprawną ważność.", None
    info = UpdateChecker("0.0.0", allowed_domains)._parse(payload)
    if info is None:
        return "Manifest nie spełnia kontraktu klienta aktualizacji.", None
    if require_installer and info.package_type != "installer":
        return "Publiczny manifest musi wskazywać instalator.", None
    suffix = Path(urllib.parse.urlparse(info.download_url).path).suffix.casefold()
    if require_installer and suffix not in {".exe", ".msi"}:
        return "Publiczny download_url nie wskazuje pliku .exe albo .msi.", None
    installer_path = Path(urllib.parse.urlparse(info.download_url).path)
    expected_name = f"Przerywnik-Setup-{info.version}{installer_path.suffix}"
    if require_installer and installer_path.name != expected_name:
        return "Nazwa instalatora nie odpowiada dokładnie wersji z manifestu.", None
    return "", info


def _read_surface(
    url: str,
    allowed_domains: list[str],
    max_bytes: int,
    *,
    exact_host: str | None = None,
) -> tuple[bytes, Any, int]:
    started = time.perf_counter()
    response = open_allowed_https(
        url,
        allowed_domains,
        timeout=12,
        user_agent=USER_AGENT,
        exact_host=exact_host,
    )
    with response:
        raw = response.read(max_bytes + 1)
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    return raw, response, elapsed_ms


def _failure(
    domain: str,
    surface: str,
    url: str,
    detail: str,
    *,
    status: int | None = None,
    content_type: str = "",
    elapsed_ms: int = 0,
    bytes_read: int = 0,
    final_url: str = "",
    sha256: str = "",
) -> SurfaceResult:
    return SurfaceResult(
        domain,
        surface,
        url,
        False,
        status,
        content_type,
        bytes_read,
        elapsed_ms,
        detail,
        final_url,
        sha256,
    )


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _check_download_alias(domain: str, expected_download_url: str) -> tuple[bool, int | None, str]:
    alias_url = f"https://{domain}/przerywnik/pobierz/"
    if not is_allowed_url(alias_url, [domain], allow_empty=False, exact_host=domain):
        return False, None, "Alias pobierania nie wskazuje dokładnej domeny strony."
    if not is_allowed_url(
        expected_download_url,
        ["eplecy.pl"],
        allow_empty=False,
        exact_host="eplecy.pl",
    ):
        return False, None, "Manifest wskazuje niedozwolony cel aliasu pobierania."

    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=system_ssl_context()),
        _NoRedirectHandler(),
    )
    request = urllib.request.Request(alias_url, headers={"User-Agent": USER_AGENT})
    response = None
    try:
        try:
            response = opener.open(request, timeout=12)
        except urllib.error.HTTPError as exc:
            response = exc
        status = int(getattr(response, "status", getattr(response, "code", 200)))
        location = str(response.headers.get("Location", "")).strip()
        cache_control = str(response.headers.get("Cache-Control", ""))
        no_store = any(
            directive.strip().casefold() == "no-store"
            for directive in cache_control.split(",")
        )
        if status != 302:
            return False, status, "Alias pobierania nie zwraca dokładnie HTTP 302."
        if location != expected_download_url:
            return False, status, "Alias pobierania nie wskazuje dokładnego URL z manifestu."
        if not no_store:
            return False, status, "Alias pobierania nie ma dyrektywy Cache-Control: no-store."
        return True, status, "OK"
    finally:
        if response is not None:
            response.close()


def check_landing(domain: str, *, expected_download_url: str | None) -> SurfaceResult:
    url = f"https://{domain}/przerywnik/"
    started = time.perf_counter()
    try:
        raw, response, elapsed_ms = _read_surface(
            url, [domain], MAX_LANDING_BYTES, exact_host=domain
        )
        content_type = response_content_type(response)
        status = int(getattr(response, "status", 200))
        final_url = str(response.geturl())
        if not is_allowed_url(
            final_url, [domain], allow_empty=False, exact_host=domain
        ):
            return _failure(
                domain,
                "landing",
                url,
                "Landing przekierowuje poza żądaną domenę.",
                status=status,
                content_type=content_type,
                elapsed_ms=elapsed_ms,
                bytes_read=len(raw),
                final_url=final_url,
            )
        if len(raw) > MAX_LANDING_BYTES:
            return _failure(domain, "landing", url, "Landing przekracza limit 1 MB.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
        if status != 200 or content_type not in HTML_CONTENT_TYPES:
            return _failure(domain, "landing", url, "Landing nie zwraca 200 HTML.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
        parser = LandingParser()
        parser.feed(raw.decode("utf-8"))
        if "przerywnik" not in parser.title.casefold():
            return _failure(domain, "landing", url, "Tytuł strony nie identyfikuje Przerywnika.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
        if parser.canonical.rstrip("/").casefold() != url.rstrip("/").casefold():
            return _failure(domain, "landing", url, "Canonical nie wskazuje bieżącej domeny.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
        if domain == "eplecy.pl" and ("noindex" in parser.robots or "nofollow" in parser.robots):
            return _failure(domain, "landing", url, "Produkcyjny landing jest wyłączony z indeksowania.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
        if not expected_download_url:
            return _failure(domain, "landing", url, "Brak poprawnego manifestu, z którym można porównać link instalatora.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
        expected = urllib.parse.urlsplit(expected_download_url)
        matching_download_found = False
        for href in parser.links:
            absolute = urllib.parse.urljoin(url, href)
            actual = urllib.parse.urlsplit(absolute)
            if actual.path == "/przerywnik/pobierz/":
                alias_url = f"https://{domain}/przerywnik/pobierz/"
                if absolute == alias_url + "?pakiet=portable":
                    continue
                if absolute != alias_url:
                    return _failure(domain, "landing", url, "Alias pobierania ma niedozwolony host, query albo fragment.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
                alias_ok, alias_status, alias_detail = _check_download_alias(domain, expected_download_url)
                if not alias_ok:
                    return _failure(domain, "landing", url, alias_detail, status=alias_status, content_type="", elapsed_ms=elapsed_ms, final_url=alias_url)
                matching_download_found = True
                continue
            if Path(actual.path).suffix.casefold() not in {".exe", ".msi"}:
                continue
            matches_manifest = (
                actual.scheme.casefold() == expected.scheme.casefold()
                and actual.netloc.casefold() == expected.netloc.casefold()
                and actual.path == expected.path
                and actual.query == expected.query
                and actual.fragment == expected.fragment
            )
            if not matches_manifest:
                return _failure(domain, "landing", url, "Landing zawiera bezpośredni link instalatora niezgodny z manifestem.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
            matching_download_found = True
        if not matching_download_found:
            return _failure(domain, "landing", url, "Link instalatora na landing page nie zgadza się z poprawnym manifestem.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url)
        return SurfaceResult(domain, "landing", url, True, status, content_type, len(raw), elapsed_ms, "OK", final_url)
    except urllib.error.HTTPError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return _failure(domain, "landing", url, f"HTTP {exc.code}.", status=exc.code, content_type=str(exc.headers.get("Content-Type", "")).split(";", 1)[0], elapsed_ms=elapsed_ms)
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return _failure(domain, "landing", url, f"Błąd połączenia: {type(exc).__name__}.", elapsed_ms=elapsed_ms)


def check_json_surface(
    domain: str,
    surface: str,
    *,
    require_installer: bool,
) -> tuple[SurfaceResult, Any | None]:
    url = f"https://{domain}/przerywnik/{surface}.json"
    started = time.perf_counter()
    try:
        exact_host = domain
        raw, response, elapsed_ms = _read_surface(
            url,
            [domain, "eplecy.pl"],
            SURFACE_LIMITS[surface],
            exact_host=exact_host,
        )
        content_type = response_content_type(response)
        status = int(getattr(response, "status", 200))
        final_url = str(response.geturl())
        if exact_host and not is_allowed_url(
            final_url, [domain, "eplecy.pl"], allow_empty=False, exact_host=domain
        ):
            return _failure(
                domain,
                surface,
                url,
                "Endpoint przekierowuje poza żądaną domenę kanału.",
                status=status,
                content_type=content_type,
                elapsed_ms=elapsed_ms,
                bytes_read=len(raw),
                final_url=final_url,
            ), None
        if len(raw) > SURFACE_LIMITS[surface]:
            return _failure(domain, surface, url, "Odpowiedź przekracza limit rozmiaru.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url), None
        if status != 200 or not (content_type in JSON_CONTENT_TYPES or content_type.endswith("+json")):
            return _failure(domain, surface, url, "Endpoint nie zwraca 200 JSON.", status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url), None
        payload = json.loads(raw.decode("utf-8"))
        info = None
        if surface == "feed":
            detail = validate_feed(payload, ["eplecy.pl"])
        elif surface == "brand":
            detail = validate_brand(payload, ["eplecy.pl"])
        else:
            detail, info = validate_update(payload, ["eplecy.pl"], require_installer=require_installer)
        if detail:
            return _failure(domain, surface, url, detail, status=status, content_type=content_type, elapsed_ms=elapsed_ms, bytes_read=len(raw), final_url=final_url, sha256=hashlib.sha256(raw).hexdigest()), None
        return SurfaceResult(
            domain,
            surface,
            url,
            True,
            status,
            content_type,
            len(raw),
            elapsed_ms,
            "OK",
            final_url,
            hashlib.sha256(raw).hexdigest(),
        ), info
    except urllib.error.HTTPError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return _failure(domain, surface, url, f"HTTP {exc.code}.", status=exc.code, content_type=str(exc.headers.get("Content-Type", "")).split(";", 1)[0], elapsed_ms=elapsed_ms), None
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return _failure(domain, surface, url, f"Błąd kontraktu: {type(exc).__name__}.", elapsed_ms=elapsed_ms), None


def check_artifact(domain: str, info: Any) -> SurfaceResult:
    url = str(info.download_url)
    started = time.perf_counter()
    try:
        digest = hashlib.sha256()
        bytes_read = 0
        exact_host = urllib.parse.urlsplit(url).hostname
        response = open_allowed_https(
            url,
            ["eplecy.pl"],
            timeout=30,
            user_agent=USER_AGENT,
            exact_host=exact_host,
        )
        with response:
            content_type = response_content_type(response)
            status = int(getattr(response, "status", 200))
            final_url = str(response.geturl())
            if not is_allowed_url(
                final_url,
                ["eplecy.pl"],
                allow_empty=False,
                exact_host=exact_host,
            ):
                return _failure(
                    domain,
                    "artifact",
                    url,
                    "Artefakt przekierowuje poza host manifestu.",
                    status=status,
                    content_type=content_type,
                    final_url=final_url,
                )
            length = response.headers.get("Content-Length")
            if length and int(length) > MAX_ARTIFACT_BYTES:
                return _failure(domain, "artifact", url, "Artefakt przekracza limit 512 MB.", status=status, content_type=content_type)
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                bytes_read += len(chunk)
                if bytes_read > MAX_ARTIFACT_BYTES:
                    return _failure(domain, "artifact", url, "Artefakt przekracza limit 512 MB.", status=status, content_type=content_type)
                digest.update(chunk)
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        checksum = digest.hexdigest()
        if status != 200 or content_type not in DOWNLOAD_CONTENT_TYPES:
            return _failure(domain, "artifact", url, "Artefakt nie zwraca 200 z binarnym MIME.", status=status, content_type=content_type, elapsed_ms=elapsed_ms)
        if checksum.casefold() != str(info.sha256).casefold():
            return SurfaceResult(domain, "artifact", url, False, status, content_type, bytes_read, elapsed_ms, "SHA-256 nie zgadza się z manifestem.", final_url, checksum)
        return SurfaceResult(domain, "artifact", url, True, status, content_type, bytes_read, elapsed_ms, "OK", final_url, checksum)
    except urllib.error.HTTPError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return _failure(domain, "artifact", url, f"HTTP {exc.code}.", status=exc.code, content_type=str(exc.headers.get("Content-Type", "")).split(";", 1)[0], elapsed_ms=elapsed_ms)
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return _failure(domain, "artifact", url, f"Błąd pobierania: {type(exc).__name__}.", elapsed_ms=elapsed_ms)


def run_contract(
    domains: list[str],
    *,
    verify_artifact: bool,
    require_installer: bool,
) -> dict[str, Any]:
    results: list[SurfaceResult] = []
    complete_domains: list[str] = []
    for domain in domains:
        domain_results = []
        update_info = None
        for surface in ("feed", "brand", "update"):
            result, info = check_json_surface(domain, surface, require_installer=require_installer)
            domain_results.append(result)
            if surface == "update":
                update_info = info
        domain_results.insert(0, check_landing(
            domain,
            expected_download_url=str(update_info.download_url) if update_info is not None else None,
        ))
        if verify_artifact:
            if update_info is not None:
                domain_results.append(check_artifact(domain, update_info))
            else:
                domain_results.append(_failure(domain, "artifact", "", "Brak poprawnego manifestu; artefakt nie został pobrany."))
        results.extend(domain_results)
        if all(result.ok for result in domain_results):
            complete_domains.append(domain)
    return {
        "schema_version": 1,
        "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "user_agent": USER_AGENT,
        "verify_artifact": verify_artifact,
        "require_installer": require_installer,
        "complete_domains": complete_domains,
        "ready": bool(complete_domains),
        "results": [asdict(result) for result in results],
    }


def markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Przerywnik — kontrakt publicznych endpointów",
        "",
        f"Sprawdzono: `{report['checked_at']}`  ",
        f"Wynik: **{'PASS' if report['ready'] else 'FAIL'}**  ",
        f"Kompletne domeny: `{', '.join(report['complete_domains']) or 'brak'}`",
        "",
        "| Domena | Powierzchnia | HTTP | MIME | Bajty | Czas | Wynik | Szczegóły |",
        "|---|---|---:|---|---:|---:|---|---|",
    ]
    for item in report["results"]:
        detail = str(item["detail"]).replace("|", "\\|")
        lines.append(
            f"| {item['domain']} | {item['surface']} | {item['status'] or '-'} | "
            f"{item['content_type'] or '-'} | {item['bytes_read']} | {item['elapsed_ms']} ms | "
            f"{'PASS' if item['ok'] else 'FAIL'} | {detail} |"
        )
    lines.extend(["", "Gotowość wymaga kompletnego zestawu na jednej domenie; wyniki nie są mieszane między hostami.", ""])
    return "\n".join(lines)


def _exclusive_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "x", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sprawdza publiczny kontrakt Przerywnika na stagingu i produkcji.")
    parser.add_argument("--domain", action="append", choices=DOMAINS, help="Sprawdź tylko wskazaną domenę (można powtórzyć).")
    parser.add_argument("--skip-artifact", action="store_true", help="Nie pobieraj instalatora; używaj tylko jako szybki healthcheck.")
    parser.add_argument("--allow-update-zip", action="store_true", help="Dopuść ZIP zamiast instalatora w manifeście.")
    parser.add_argument("--report-only", action="store_true", help="Zwróć kod 0 nawet przy niekompletnej powierzchni.")
    parser.add_argument("--json-output", type=Path, help="Zapisz dowód JSON do nowego pliku.")
    parser.add_argument("--markdown-output", type=Path, help="Zapisz czytelny dowód Markdown do nowego pliku.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    report = run_contract(
        args.domain or list(DOMAINS),
        verify_artifact=not args.skip_artifact,
        require_installer=not args.allow_update_zip,
    )
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    print(payload, end="")
    if args.json_output:
        _exclusive_write(args.json_output, payload)
    if args.markdown_output:
        _exclusive_write(args.markdown_output, markdown_report(report))
    return 0 if report["ready"] or args.report_only else 1


if __name__ == "__main__":
    raise SystemExit(main())
