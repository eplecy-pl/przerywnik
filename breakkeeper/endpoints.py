from __future__ import annotations

from dataclasses import dataclass
import json
import sys
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from . import APP_VERSION
from .networking import is_allowed_url


PUBLIC_ENDPOINTS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "remote_feed_url": ("https://eplecy.pl/przerywnik/feed.json",),
        "update_manifest_url": ("https://eplecy.pl/przerywnik/update.json",),
        "brand_profile_url": ("https://eplecy.pl/przerywnik/brand.json",),
    }
)
PUBLIC_ALLOWED_DOMAINS = ("eplecy.pl",)


@dataclass(frozen=True)
class EndpointPolicy:
    """Build/runtime network policy. Private policies must be supplied explicitly."""

    endpoints: Mapping[str, tuple[str, ...]]
    allowed_domains: tuple[str, ...]


PUBLIC_ENDPOINT_POLICY = EndpointPolicy(PUBLIC_ENDPOINTS, PUBLIC_ALLOWED_DOMAINS)


def private_endpoint_policy(
    endpoints: Mapping[str, tuple[str, ...] | list[str]],
    allowed_domains: tuple[str, ...] | list[str],
) -> EndpointPolicy:
    """Create a non-default policy for an explicitly private build or test."""

    cleaned_domains = tuple(
        str(domain).strip().rstrip(".").casefold()
        for domain in allowed_domains
        if str(domain).strip()
    )
    if not cleaned_domains:
        raise ValueError("Prywatna polityka endpointów wymaga dozwolonych domen.")
    cleaned: dict[str, tuple[str, ...]] = {}
    for key, values in endpoints.items():
        if key not in PUBLIC_ENDPOINTS:
            raise ValueError(f"Nieznany endpoint: {key}")
        urls = tuple(str(value).strip() for value in values if str(value).strip())
        if any(not is_allowed_url(url, list(cleaned_domains), allow_empty=False) for url in urls):
            raise ValueError(f"Endpoint {key} wykracza poza prywatną politykę HTTPS.")
        cleaned[key] = urls
    return EndpointPolicy(cleaned, cleaned_domains)


def load_build_policy(path: Path) -> EndpointPolicy:
    """Only the package's build resource selects its environment."""
    if not path.is_file():
        return PUBLIC_ENDPOINT_POLICY
    if path.stat().st_size > 16_384:
        raise ValueError("Nieprawidłowa polityka sieciowa aplikacji.")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        raise ValueError("Nieprawidłowa polityka sieciowa aplikacji.")
    if payload.get("environment") == "production":
        return PUBLIC_ENDPOINT_POLICY
    if payload.get("environment") != "private":
        raise ValueError("Nieznane środowisko sieciowe aplikacji.")
    domains, endpoints = payload.get("allowed_domains"), payload.get("endpoints")
    if not isinstance(domains, list) or not isinstance(endpoints, dict) or set(endpoints) != set(PUBLIC_ENDPOINTS):
        raise ValueError("Niekompletna prywatna polityka sieciowa.")
    if any(not isinstance(value, list) or not value or not all(isinstance(url, str) for url in value)
           for value in endpoints.values()):
        raise ValueError("Nieprawidłowe prywatne endpointy.")
    return private_endpoint_policy(endpoints, domains)


RUNTIME_ENDPOINT_POLICY = load_build_policy(
    Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "runtime_policy.json"
)


def endpoint_candidates(
    config: dict[str, Any],
    singular_key: str,
    allowed_domains: list[str] | tuple[str, ...] | None = None,
    current_version: str = APP_VERSION,
    *,
    policy: EndpointPolicy | None = None,
) -> tuple[str, ...]:
    """Return configured candidates bounded by an explicit build policy.

    Version/channel is intentionally not consulted: public beta and stable both
    use the production policy. Legacy URLs can only narrow or reorder the
    policy's candidates; they can never introduce a new host or URL.
    """

    del current_version  # Kept for compatibility with existing callers.
    active_policy = policy or RUNTIME_ENDPOINT_POLICY
    approved = active_policy.endpoints.get(singular_key)
    if not approved:
        return ()

    plural_key = f"{singular_key}s"
    configured = config.get(plural_key)
    raw_candidates = list(configured) if isinstance(configured, (list, tuple)) else []
    singular = config.get(singular_key)
    if isinstance(singular, str):
        raw_candidates.append(singular)

    domains = list(active_policy.allowed_domains)
    if allowed_domains is not None:
        # Caller restrictions may narrow the build policy, never widen it.
        requested = {str(domain).strip().rstrip(".").casefold() for domain in allowed_domains}
        domains = [domain for domain in domains if domain.casefold() in requested]
    approved_by_identity = {url.strip().casefold(): url for url in approved}
    ordered: list[str] = []
    seen: set[str] = set()
    for value in raw_candidates:
        if not isinstance(value, str):
            continue
        identity = value.strip().casefold()
        candidate = approved_by_identity.get(identity)
        if (
            candidate is None
            or identity in seen
            or not is_allowed_url(candidate, domains, allow_empty=False)
        ):
            continue
        seen.add(identity)
        ordered.append(candidate)
    # A stale or empty user config must still recover to the package policy.
    if not ordered:
        ordered.extend(
            url for url in approved
            if is_allowed_url(url, domains, allow_empty=False)
        )
    return tuple(ordered)
