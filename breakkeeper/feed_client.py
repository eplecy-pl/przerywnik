from __future__ import annotations

import datetime as dt
import json
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from .logging_utils import log_error
from .networking import JSON_CONTENT_TYPES, is_allowed_url, open_allowed_https, require_content_type


USER_AGENT = "Przerywnik/1.0"
MAX_FEED_BYTES = 256_000
ALLOWED_TONES = ("balanced", "humorous", "serious")


@dataclass
class FeedResult:
    quotes: list[dict[str, Any]] = field(default_factory=list)
    materials: list[dict[str, Any]] = field(default_factory=list)
    high_priority: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""


def has_markup(value: str) -> bool:
    return "<" in value or ">" in value


def active_between(item: dict[str, Any], today: str) -> bool:
    try:
        current = dt.date.fromisoformat(str(today)[:10])
    except ValueError:
        current = dt.date.today()
    start = parse_feed_date(item.get("start_at") or item.get("active_from"), dt.date(1970, 1, 1))
    end = parse_feed_date(item.get("end_at") or item.get("active_to"), dt.date(2099, 12, 31))
    if start is None or end is None:
        return False
    return start <= current <= end


def parse_feed_date(value: Any, default: dt.date) -> dt.date | None:
    if value in (None, ""):
        return default
    try:
        return dt.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def normalize_url(url: str, campaign: str) -> str:
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url)
    query = dict(urllib.parse.parse_qsl(parsed.query))
    query.setdefault("utm_source", "przerywnik")
    query.setdefault("utm_medium", "app")
    if campaign:
        query.setdefault("utm_campaign", campaign)
    return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(query)))


def sanitize_tones(value: Any) -> list[str]:
    if not isinstance(value, list):
        return ["balanced"]
    tones: list[str] = []
    for item in value:
        clean = str(item).strip().lower()
        if clean in ALLOWED_TONES and clean not in tones:
            tones.append(clean)
    return tones or ["balanced"]


class FeedClient:
    def __init__(self, allowed_domains: list[str]) -> None:
        self.allowed_domains = allowed_domains

    def fetch(self, url: str) -> FeedResult:
        if not url:
            return FeedResult()
        if not is_allowed_url(url, self.allowed_domains):
            return FeedResult(error="Feed jest poza dozwoloną domeną.")
        try:
            with open_allowed_https(
                url,
                self.allowed_domains,
                timeout=5,
                user_agent=USER_AGENT,
                exact_host=urllib.parse.urlsplit(url).hostname,
            ) as response:
                require_content_type(response, JSON_CONTENT_TYPES, allow_json_suffix=True)
                raw = response.read(MAX_FEED_BYTES + 1)
            if len(raw) > MAX_FEED_BYTES:
                return FeedResult(error="Feed jest zbyt duży.")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                return FeedResult(error="Feed ma niepoprawny format.")
            return self.parse(data)
        except Exception as exc:
            log_error("Nie udało się pobrać feedu", exc)
            return FeedResult(error="Nie udało się pobrać feedu.")

    def parse(self, data: dict[str, Any]) -> FeedResult:
        today = dt.date.today().isoformat()
        result = FeedResult()
        campaigns = data.get("campaigns", [])
        if not isinstance(campaigns, list):
            return result

        for campaign in campaigns:
            if not isinstance(campaign, dict) or not active_between(campaign, today):
                continue
            campaign_id = str(campaign.get("id", "campaign"))
            campaign_priority = str(campaign.get("priority", "normal"))
            campaign_type = str(campaign.get("type", "quote"))
            records = campaign.get("items") or campaign.get("quotes") or []
            if isinstance(records, dict):
                records = [records]
            if not isinstance(records, list):
                continue
            for record in records:
                if isinstance(record, dict) and not active_between(record, today):
                    continue
                normalized = self._normalize_record(record, campaign_id, campaign_type, campaign_priority)
                if not normalized:
                    continue
                # Keep the intersection for later selection, including offline use.
                starts = [parse_feed_date(item.get("start_at") or item.get("active_from"), dt.date(1970, 1, 1)) for item in (campaign, record)]
                ends = [parse_feed_date(item.get("end_at") or item.get("active_to"), dt.date(2099, 12, 31)) for item in (campaign, record)]
                if any(bound is None for bound in (*starts, *ends)):
                    continue
                normalized["active_from"] = max(starts).isoformat()
                normalized["active_to"] = min(ends).isoformat()
                if normalized["priority"] == "high":
                    result.high_priority.append(normalized)
                elif normalized["type"] == "material":
                    result.materials.append(normalized)
                else:
                    result.quotes.append(normalized)
        return result

    def _normalize_record(self, record: dict[str, Any], campaign_id: str, campaign_type: str, campaign_priority: str) -> dict[str, Any] | None:
        if not isinstance(record, dict):
            return None
        title = str(record.get("title", "")).strip()
        text = str(record.get("body") or record.get("text") or "").strip()
        cta_text = str(record.get("cta_text") or record.get("action_text") or "").strip()
        url = str(record.get("url") or record.get("action_link") or "").strip()
        if not text or has_markup(text) or has_markup(title) or has_markup(cta_text):
            return None
        if len(text) > 420 or len(title) > 90 or len(cta_text) > 70:
            return None
        if not is_allowed_url(url, self.allowed_domains):
            return None
        priority = str(record.get("priority", campaign_priority)).lower()
        item_type = str(record.get("type", campaign_type)).lower()
        content_kind = str(record.get("content_kind", "")).strip().lower()
        utm_campaign = str(record.get("utm_campaign", campaign_id)).strip()
        return {
            "id": str(record.get("id", f"{campaign_id}:{text[:30]}")),
            "type": item_type if item_type in {"quote", "material", "message"} else "quote",
            "priority": "high" if priority == "high" else "normal",
            "category": str(record.get("category", "Polecana przerwa")),
            "title": title,
            "text": text,
            "action_text": cta_text,
            "action_link": normalize_url(url, utm_campaign),
            "content_kind": content_kind if content_kind in {"education", "promotion"} else "",
            "tones": sanitize_tones(record.get("tones")),
            "requires_mdr": bool(record.get("requires_mdr", False)),
            "requires_educational_disclaimer": bool(record.get("requires_educational_disclaimer", True)),
        }
