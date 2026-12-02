from __future__ import annotations

import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Iterable

import truststore


JSON_CONTENT_TYPES = frozenset({"application/json"})
YAML_CONTENT_TYPES = frozenset(
    {
        "application/yaml",
        "application/x-yaml",
        "text/yaml",
        "text/x-yaml",
    }
)
DOWNLOAD_CONTENT_TYPES = frozenset(
    {
        "application/octet-stream",
        "application/zip",
        "application/x-zip-compressed",
        "application/x-msdownload",
        "application/x-msi",
    }
)


def system_ssl_context():
    """Use the Windows trust store without wrapping an injected context twice."""

    context_module = str(getattr(ssl.SSLContext, "__module__", "")).casefold()
    if "truststore" in context_module:
        # pip-system-certs already injected a Truststore SSLContext process-wide.
        return ssl.create_default_context()
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def is_allowed_url(
    url: str,
    allowed_domains: list[str],
    *,
    allow_empty: bool = True,
    exact_host: str | None = None,
    allowed_hosts: Iterable[str] | None = None,
) -> bool:
    if not url:
        return allow_empty
    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            return False
        port = parsed.port
        host = parsed.hostname.rstrip(".").casefold()
    except ValueError:
        return False
    if port not in (None, 443):
        return False
    if exact_host is not None:
        expected_host = str(exact_host).strip().rstrip(".").casefold()
        if not expected_host or host != expected_host:
            return False
    if allowed_hosts is not None:
        exact_hosts = {
            str(item).strip().rstrip(".").casefold()
            for item in allowed_hosts
            if str(item).strip()
        }
        return host in exact_hosts
    domains = [str(domain).strip().rstrip(".").casefold() for domain in allowed_domains]
    return any(
        host in {"eplecy.pl", "www.eplecy.pl"} if domain == "eplecy.pl"
        else (host == domain or host.endswith("." + domain))
        for domain in domains if domain
    )


class AllowedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_domains: list[str], *, exact_host: str | None = None) -> None:
        super().__init__()
        self.allowed_domains = allowed_domains
        self.exact_host = exact_host

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if not is_allowed_url(
            newurl,
            self.allowed_domains,
            allow_empty=False,
            exact_host=self.exact_host,
        ):
            raise urllib.error.HTTPError(newurl, 403, "Przekierowanie poza dozwoloną domenę", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_allowed_https(
    url: str,
    allowed_domains: list[str],
    *,
    timeout: float,
    user_agent: str,
    exact_host: str | None = None,
    if_none_match: str | None = None,
):
    if not is_allowed_url(
        url, allowed_domains, allow_empty=False, exact_host=exact_host
    ):
        raise ValueError("Adres jest poza dozwoloną domeną HTTPS.")
    tls_context = system_ssl_context()
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=tls_context),
        AllowedRedirectHandler(allowed_domains, exact_host=exact_host),
    )
    headers = {"User-Agent": user_agent}
    if if_none_match is not None:
        if (
            not isinstance(if_none_match, str)
            or not if_none_match
            or len(if_none_match) > 1024
            or any(ord(char) < 0x20 or ord(char) == 0x7F for char in if_none_match)
        ):
            raise ValueError("Nieprawidłowa wartość If-None-Match.")
        headers["If-None-Match"] = if_none_match
    request = urllib.request.Request(url, headers=headers)
    response = opener.open(request, timeout=timeout)
    final_url = response.geturl()
    if not is_allowed_url(
        final_url,
        allowed_domains,
        allow_empty=False,
        exact_host=exact_host,
    ):
        response.close()
        raise ValueError("Odpowiedź pochodzi spoza dozwolonej domeny HTTPS.")
    return response


def response_content_type(response) -> str:  # noqa: ANN001
    raw = str(response.headers.get("Content-Type", ""))
    return raw.split(";", 1)[0].strip().casefold()


def require_content_type(response, accepted: Iterable[str], *, allow_json_suffix: bool = False) -> str:  # noqa: ANN001
    content_type = response_content_type(response)
    normalized = {str(item).casefold() for item in accepted}
    if content_type in normalized or (allow_json_suffix and content_type.endswith("+json")):
        return content_type
    raise ValueError("Serwer zwrócił nieoczekiwany typ pliku.")
