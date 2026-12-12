from __future__ import annotations

import os
import stat
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from .accessibility import safe_break_background
from .app_paths import DEFAULT_CONFIG_FILE, USER_CONFIG_FILE
from .endpoints import PUBLIC_ENDPOINTS, RUNTIME_ENDPOINT_POLICY, endpoint_candidates
from .local_data_recovery import local_file_exists, preserve_invalid_file
from .logging_utils import log_error
from .presets import (PRESETS, PRESET_LABELS, matches_preset, apply_preset,
                      effective_custom_notifications, preset_options, validate_profile_name,
                      profile_name_key, RESERVED_PROFILE_NAME_KEYS)
from .protected_apps import custom_entry_key, normalize_exe_name


DEFAULT_CONFIG: dict[str, Any] = {
    "work_time_minutes": 30,
    "break_time_minutes": 2,
    "notifications_seconds_before": [1200, 600, 300, 120, 30],
    "sound_enabled": False,
    "notification_duration_seconds": 6,
    "remote_feed_url": "https://eplecy.pl/przerywnik/feed.json",
    "update_manifest_url": "https://eplecy.pl/przerywnik/update.json",
    "brand_profile_url": "https://eplecy.pl/przerywnik/brand.json",
    "remote_feed_urls": list(PUBLIC_ENDPOINTS["remote_feed_url"]),
    "update_manifest_urls": list(PUBLIC_ENDPOINTS["update_manifest_url"]),
    "brand_profile_urls": list(PUBLIC_ENDPOINTS["brand_profile_url"]),
    "brand_ad_frequency": 4,
    "snooze_minutes": 5,
    "snooze_short_seconds": 30,
    "snooze_long_seconds": 300,
    "feed_refresh_hours": 6,
    "update_check_hours": 24,
    "stats": {
        "weekly_break_goal": 20,
        "support_prompt_dismissed": False,
        "star_prompt_seen": False,
        "update_bubbles": True,
        "achievement_bubbles": True,
        "support_requests": True,
        "weekly_goal_bubbles": True,
        "weekly_summary_bubbles": False,
        "stalled_timer_bubbles": False,
        "issue_bubbles": True,
        "star_done": False,
        "share_done": False,
        "checklist_prompt_seen": False,
    },
    "appearance": {
        "app_theme": "system",
        "panel_zoom": 100,
        "break_follows_theme": False,
        "background_color": "#050505",
        "background_image": "",
        "show_timer": True,
        "show_checklist": True,
        "checklist_received": False,
        "show_brand_footer": True,
        "show_space_hint": True,
        "panel_after_manual_start": "hide",
        "panel_close_action": "hide",
        "panel_position": None,
        "panel_position_boot_id": None,
    },
    "content": {
        "language": "pl",
        "tone_mode": "balanced",
        "educational_materials_enabled": True,
        "promotional_materials_enabled": True,
        "remote_content_enabled": True,
        "quote_max_length": 240,
        "allowed_domains": ["eplecy.pl", "www.eplecy.pl"],
    },
    "gamification": {
        "points_enabled": True,
    },
    "network": {
        "update_checks_enabled": True,
    },
    "break_time_seconds": 120,
    "presets": {
        "active": "domyslny",
        "user_profiles": [],
        "custom": {
            "work_time_minutes": 30,
            "break_time_minutes": 2,
            "break_time_seconds": 120,
            "notifications_seconds_before": [1200, 600, 300, 120, 30],
            "notifications_mode": "auto",
        }
    },
    "behavior": {
        "auto_close_break_screen": False,
        "pass_through_break": False,
        "full_pass_through_break": False,
        "afk_enabled": True,
        "afk_credit_enabled": True,
        "system_break_credit_enabled": True,
        "system_return_mode": "adaptive",
        "protected_apps_enabled": True,
        "protected_apps_disabled": [],
        "protected_apps_custom": [],
        "afk_threshold_minutes": 7,
        "presentation_mode_enabled": True,
        "flow_detection_enabled": True,
        "flow_postpone_seconds": 10,
        "flow_max_postpone_total_seconds": 90,
        "eye_care_enabled": False,
    },
    "autorun": {
        "enabled": False,
        "start_timer_on_launch": True,
    },
    "onboarding": {
        "completed": False,
        "manual_start_intro_seen": False,
        "version": 5,
        "installer_choices_applied": False,
        "current_step": 1,
        "pending_preset": "domyslny",
        "pending_tone_mode": "balanced",
        "pending_points_enabled": True,
        "pending_update_checks_enabled": True,
        "pending_autorun_enabled": True,
        "pending_start_timer_on_launch": True,
    },
}


def as_int(value: Any, default: int, minimum: int = 0, maximum: int = 86_400) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, parsed))


def as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "tak", "on"}:
            return True
        if lowered in {"false", "0", "no", "nie", "off"}:
            return False
    return default


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def normalize_notification_times(values: Any, work_minutes: int) -> list[int]:
    """Keep positive unique remaining-time alerts strictly inside a work interval."""
    if not isinstance(values, (list, tuple)):
        return []
    return sorted({seconds for value in values
                   if not isinstance(value, bool)
                   if 0 < (seconds := as_int(value, 0, 0, 86_400)) < work_minutes * 60}, reverse=True)


def _with_custom_notification_provenance(config: dict[str, Any]) -> dict[str, Any]:
    """Infer legacy intent before factory defaults obscure absent fields."""
    config = deepcopy(config)
    presets = config.get("presets")
    if not isinstance(presets, dict):
        return config
    custom = presets.get("custom")
    if not isinstance(custom, dict):
        custom = {}
        presets["custom"] = custom
    active = presets.get("active") == "custom"
    if active:
        for field in ("work_time_minutes", "break_time_minutes", "break_time_seconds"):
            if field not in custom and field in config:
                custom[field] = config[field]
    if "break_time_seconds" not in custom and "break_time_minutes" in custom:
        custom["break_time_seconds"] = as_int(custom["break_time_minutes"], 2, 1, 120) * 60
    if custom.get("notifications_mode") not in {"auto", "manual"}:
        if isinstance(custom.get("notifications_seconds_before"), list):
            custom["notifications_mode"] = "manual"
        elif active and isinstance(config.get("notifications_seconds_before"), list):
            custom["notifications_mode"] = "manual"
            custom["notifications_seconds_before"] = deepcopy(config["notifications_seconds_before"])
        else:
            custom["notifications_mode"] = "auto"
    return config


def _normalize_user_profiles(presets):
    profiles = []
    seen_ids = set()
    seen_names = set(RESERVED_PROFILE_NAME_KEYS)
    valid_profiles = []
    for raw in presets.get("user_profiles", []) if isinstance(presets.get("user_profiles"), list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            name = validate_profile_name(raw.get("name"), allow_reserved=True)
        except ValueError:
            continue
        valid_profiles.append((raw, name))
    original_names = {profile_name_key(name) for _, name in valid_profiles}
    for raw, name in valid_profiles:
        if profile_name_key(name) in seen_names:
            name = _available_profile_name(name, seen_names | original_names)
        seen_names.add(profile_name_key(name))
        profile = deepcopy(raw)
        key = profile.get("id")
        if not isinstance(key, str) or not key.startswith("user_") or key in seen_ids:
            key = "user_" + uuid.uuid4().hex
        seen_ids.add(key)
        profile.update(id=key, name=name)
        profile["work_time_minutes"] = as_int(profile.get("work_time_minutes"), 30, 1, 720)
        profile["break_time_seconds"] = as_int(profile.get("break_time_seconds"), 120, 1, 7200)
        profile["break_time_minutes"] = max(1, profile["break_time_seconds"] // 60)
        values = profile.get("notifications_seconds_before")
        if profile.get("notifications_mode") not in {"manual", "auto"}:
            profile["notifications_mode"] = "manual" if isinstance(values, list) else "auto"
        profile["notifications_seconds_before"] = normalize_notification_times(values, 1441)
        profiles.append(profile)
    presets["user_profiles"] = profiles


def _available_profile_name(base, names):
    name = base
    suffix = 2
    while profile_name_key(name) in names:
        ending = f" {suffix}"
        name = base[:40 - len(ending)].rstrip() + ending
        suffix += 1
    return name


def _migrate_custom_profile(presets, defaults):
    if presets.get("named_profiles_version") == 1:
        return
    custom = presets["custom"]
    meaningful = (presets["active"] == "custom" or any(custom.get(key) != defaults[key]
                  for key in ("work_time_minutes", "break_time_seconds"))
                  or (custom.get("notifications_mode") == "manual"
                      and custom.get("notifications_seconds_before") != defaults["notifications_seconds_before"]))
    if meaningful:
        # The deterministic migration ID also keeps repeated reads of old files stable.
        key = "user_" + uuid.uuid5(uuid.NAMESPACE_URL, "przerywnik:legacy-custom").hex
        if not any(profile["id"] == key for profile in presets["user_profiles"]):
            names = {profile_name_key(profile["name"]) for profile in presets["user_profiles"]}
            name = _available_profile_name("Mój rytm", names)
            presets["user_profiles"].append(dict(deepcopy(custom), id=key, name=name))
        if presets["active"] == "custom":
            presets["active"] = key
    presets["named_profiles_version"] = 1


def validate_config(config: dict[str, Any]) -> dict[str, Any]:
    defaults = deepcopy(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        return defaults
    config = _with_custom_notification_provenance(config)
    clean = deep_merge(defaults, config)
    if not isinstance(clean.get("presets"), dict):
        clean["presets"] = deepcopy(defaults["presets"])
    _normalize_user_profiles(clean["presets"])
    requested = config.get("presets", {}).get("active") if isinstance(config.get("presets"), dict) else None
    if isinstance(requested, str) and requested in preset_options(clean) and requested != "custom" and not any(key in config for key in ("work_time_minutes", "break_time_minutes", "break_time_seconds")):
        apply_preset(clean, requested)
        config = dict(config, break_time_seconds=clean["break_time_seconds"])

    clean["work_time_minutes"] = as_int(clean.get("work_time_minutes"), defaults["work_time_minutes"], 1, 720)
    clean["break_time_minutes"] = as_int(clean.get("break_time_minutes"), defaults["break_time_minutes"], 1, 120)
    clean["notification_duration_seconds"] = as_int(
        clean.get("notification_duration_seconds"),
        defaults["notification_duration_seconds"],
        1,
        120,
    )
    clean["brand_ad_frequency"] = as_int(clean.get("brand_ad_frequency"), defaults["brand_ad_frequency"], 0, 999)
    clean["snooze_minutes"] = as_int(clean.get("snooze_minutes"), defaults["snooze_minutes"], 1, 120)
    # A legacy-only Esc duration becomes the shared long duration. A separately
    # saved long duration always wins; retaining the legacy key supports rollback.
    if "snooze_long_seconds" not in config and "snooze_minutes" in config:
        clean["snooze_long_seconds"] = clean["snooze_minutes"] * 60
    for key in ("snooze_short_seconds", "snooze_long_seconds"):
        clean[key] = as_int(clean.get(key), defaults[key], 1, 86_400)
    clean["feed_refresh_hours"] = as_int(clean.get("feed_refresh_hours"), defaults["feed_refresh_hours"], 1, 168)
    clean["update_check_hours"] = as_int(clean.get("update_check_hours"), defaults["update_check_hours"], 1, 168)
    clean["sound_enabled"] = as_bool(clean.get("sound_enabled"), defaults["sound_enabled"])

    notifications = clean.get("notifications_seconds_before")
    if not isinstance(notifications, list):
        notifications = defaults["notifications_seconds_before"]
    if "notifications_seconds_before" not in config and requested in PRESETS:
        notifications = PRESETS[requested].notifications_seconds_before
    clean["notifications_seconds_before"] = normalize_notification_times(notifications, clean["work_time_minutes"])

    for url_key in ("remote_feed_url", "update_manifest_url", "brand_profile_url"):
        if not isinstance(clean.get(url_key), str):
            clean[url_key] = defaults[url_key]
        plural_key = f"{url_key}s"
        values = clean.get(plural_key)
        if not isinstance(values, list):
            values = defaults[plural_key]
        clean[plural_key] = [
            str(value).strip()
            for value in values
            if isinstance(value, str) and value.strip()
        ] or list(defaults[plural_key])

    if not isinstance(clean.get("appearance"), dict):
        clean["appearance"] = deepcopy(defaults["appearance"])
    appearance = deep_merge(defaults["appearance"], clean["appearance"])
    if appearance.get("panel_zoom") not in (100, 110, 120, 130):
        appearance["panel_zoom"] = 100
    theme = str(appearance.get("app_theme", defaults["appearance"]["app_theme"])).strip().lower()
    appearance["app_theme"] = theme if theme in {"light", "dark", "system"} else defaults["appearance"]["app_theme"]
    for bool_key in ("break_follows_theme", "show_timer", "show_checklist", "checklist_received", "show_brand_footer", "show_space_hint"):
        appearance[bool_key] = as_bool(appearance.get(bool_key), defaults["appearance"][bool_key])
    appearance["background_color"] = safe_break_background(appearance.get("background_color"))
    if not isinstance(appearance.get("background_image"), str):
        appearance["background_image"] = defaults["appearance"]["background_image"]
    panel_after_start = str(
        appearance.get("panel_after_manual_start", defaults["appearance"]["panel_after_manual_start"])
    ).strip().lower()
    appearance["panel_after_manual_start"] = (
        panel_after_start if panel_after_start in {"hide", "keep"} else defaults["appearance"]["panel_after_manual_start"]
    )
    close_action = str(appearance.get("panel_close_action", "hide")).strip().lower()
    appearance["panel_close_action"] = close_action if close_action in {"hide", "quit"} else "hide"
    try:
        boot_id = uuid.UUID(str(appearance.get("panel_position_boot_id")))
        appearance["panel_position_boot_id"] = str(boot_id) if boot_id.int else None
    except (ValueError, AttributeError, TypeError):
        appearance["panel_position_boot_id"] = None
    position = appearance.get("panel_position")
    if not (isinstance(position, dict) and all(type(position.get(key)) is int for key in ("x", "y", "width", "height"))
            and 100 <= position["width"] <= 20000 and 100 <= position["height"] <= 20000
            and abs(position["x"]) <= 100000 and abs(position["y"]) <= 100000):
        appearance["panel_position"] = None
    else:
        position["dpi"] = position.get("dpi", 96) if type(position.get("dpi", 96)) is int and 48 <= position.get("dpi", 96) <= 768 else 96
        position["device"] = position.get("device", "") if isinstance(position.get("device", ""), str) else ""
    clean["appearance"] = appearance

    if not isinstance(clean.get("content"), dict):
        clean["content"] = deepcopy(defaults["content"])
    content = deep_merge(defaults["content"], clean["content"])
    language = str(content.get("language", defaults["content"]["language"])).strip().lower()
    content["language"] = language if language else defaults["content"]["language"]
    tone_mode = str(content.get("tone_mode", defaults["content"]["tone_mode"])).strip().lower()
    content["tone_mode"] = tone_mode if tone_mode in {"balanced", "humorous", "serious"} else defaults["content"]["tone_mode"]
    for bool_key in ("educational_materials_enabled", "promotional_materials_enabled", "remote_content_enabled"):
        content[bool_key] = as_bool(content.get(bool_key), defaults["content"][bool_key])
    content["quote_max_length"] = as_int(content.get("quote_max_length"), defaults["content"]["quote_max_length"], 60, 600)
    domains = content.get("allowed_domains")
    if not isinstance(domains, list):
        domains = defaults["content"]["allowed_domains"]
    permitted = set(RUNTIME_ENDPOINT_POLICY.allowed_domains)
    if permitted == {"eplecy.pl"}:
        permitted.add("www.eplecy.pl")
    content["allowed_domains"] = [
        domain for value in domains if isinstance(value, str)
        if (domain := value.strip().lower().rstrip(".")) in permitted
    ] or sorted(permitted)
    clean["content"] = content
    for key in PUBLIC_ENDPOINTS:
        urls = endpoint_candidates(clean, key, policy=RUNTIME_ENDPOINT_POLICY)
        clean[key] = urls[0]
        clean[f"{key}s"] = list(urls)

    if not isinstance(clean.get("gamification"), dict):
        clean["gamification"] = deepcopy(defaults["gamification"])
    gamification = deep_merge(defaults["gamification"], clean["gamification"])
    gamification["points_enabled"] = as_bool(
        gamification.get("points_enabled"), defaults["gamification"]["points_enabled"]
    )
    clean["gamification"] = gamification

    if not isinstance(clean.get("network"), dict):
        clean["network"] = deepcopy(defaults["network"])
    network = deep_merge(defaults["network"], clean["network"])
    network["update_checks_enabled"] = as_bool(
        network.get("update_checks_enabled"), defaults["network"]["update_checks_enabled"]
    )
    clean["network"] = network

    if not isinstance(clean.get("stats"), dict):
        clean["stats"] = deepcopy(defaults["stats"])
    stats = deep_merge(defaults["stats"], clean["stats"])
    stats["weekly_break_goal"] = as_int(stats.get("weekly_break_goal"), defaults["stats"]["weekly_break_goal"], 1, 200)
    for key in ("support_prompt_dismissed", "star_prompt_seen", "checklist_prompt_seen"):
        stats[key] = as_bool(stats.get(key), False)
    for key in ("update_bubbles", "achievement_bubbles", "support_requests", "star_done", "share_done",
                "weekly_goal_bubbles", "weekly_summary_bubbles", "stalled_timer_bubbles", "issue_bubbles"):
        stats[key] = as_bool(stats.get(key), defaults["stats"][key])
    clean["stats"] = stats

    if not isinstance(clean.get("autorun"), dict):
        clean["autorun"] = deepcopy(defaults["autorun"])
    autorun = deep_merge(defaults["autorun"], clean["autorun"])
    for bool_key in ("enabled", "start_timer_on_launch"):
        autorun[bool_key] = as_bool(autorun.get(bool_key), defaults["autorun"][bool_key])
    clean["autorun"] = autorun

    if not isinstance(clean.get("onboarding"), dict):
        clean["onboarding"] = deepcopy(defaults["onboarding"])
    onboarding = deep_merge(defaults["onboarding"], clean["onboarding"])
    onboarding["completed"] = as_bool(onboarding.get("completed"), defaults["onboarding"]["completed"])
    onboarding["manual_start_intro_seen"] = as_bool(onboarding.get("manual_start_intro_seen"), False)
    onboarding["version"] = as_int(onboarding.get("version"), defaults["onboarding"]["version"], 1, 100)
    onboarding["current_step"] = as_int(onboarding.get("current_step"), defaults["onboarding"]["current_step"], 1, 4)
    onboarding["installer_choices_applied"] = as_bool(onboarding.get("installer_choices_applied"), False)
    raw_presets = clean.get("presets") if isinstance(clean.get("presets"), dict) else defaults["presets"]
    active_preset_fallback = str(raw_presets.get("active", defaults["presets"]["active"])).strip().lower()
    if active_preset_fallback not in preset_options(clean):
        active_preset_fallback = defaults["presets"]["active"]
    pending_preset = str(onboarding.get("pending_preset", active_preset_fallback)).strip().lower()
    onboarding["pending_preset"] = pending_preset if pending_preset in preset_options(clean) else active_preset_fallback
    pending_tone = str(onboarding.get("pending_tone_mode", content["tone_mode"])).strip().lower()
    onboarding["pending_tone_mode"] = pending_tone if pending_tone in {"balanced", "humorous", "serious"} else content["tone_mode"]
    onboarding["pending_points_enabled"] = as_bool(
        onboarding.get("pending_points_enabled"), gamification["points_enabled"]
    )
    onboarding["pending_update_checks_enabled"] = as_bool(
        onboarding.get("pending_update_checks_enabled"), network["update_checks_enabled"]
    )
    for bool_key in ("pending_autorun_enabled", "pending_start_timer_on_launch"):
        onboarding[bool_key] = as_bool(onboarding.get(bool_key), defaults["onboarding"][bool_key])
    clean["onboarding"] = onboarding

    seconds = config.get("break_time_seconds", int(clean["break_time_minutes"]) * 60)
    clean["break_time_seconds"] = as_int(seconds, int(clean["break_time_minutes"]) * 60, 1, 7200)

    if not isinstance(clean.get("presets"), dict):
        clean["presets"] = deepcopy(defaults["presets"])
    presets = deep_merge(defaults["presets"], clean["presets"])
    reminders = presets.get("reminders")
    if reminders is not None:
        presets["reminders"] = {
            key: normalize_notification_times(values, PRESETS[key].work_minutes)
            for key, values in (reminders.items() if isinstance(reminders, dict) else ())
            if key in PRESETS and isinstance(values, list)
        }
    if not isinstance(presets.get("custom"), dict):
        presets["custom"] = deepcopy(defaults["presets"]["custom"])
    active_preset = str(presets.get("active", defaults["presets"]["active"])).strip().lower()
    presets["active"] = active_preset if active_preset in preset_options(clean) else defaults["presets"]["active"]
    presets["custom"]["work_time_minutes"] = as_int(presets["custom"].get("work_time_minutes"), defaults["presets"]["custom"]["work_time_minutes"], 1, 720)
    presets["custom"]["break_time_minutes"] = as_int(presets["custom"].get("break_time_minutes"), defaults["presets"]["custom"]["break_time_minutes"], 1, 120)
    presets["custom"]["break_time_seconds"] = as_int(presets["custom"].get("break_time_seconds"), defaults["presets"]["custom"]["break_time_seconds"], 1, 7200)
    presets["custom"]["break_time_minutes"] = max(1, presets["custom"]["break_time_seconds"] // 60)
    presets["custom"]["notifications_seconds_before"] = normalize_notification_times(
        presets["custom"].get("notifications_seconds_before"), 1441)
    if presets["custom"].get("notifications_mode") not in {"auto", "manual"}:
        presets["custom"]["notifications_mode"] = "auto"
    if presets["active"] != "custom" and not matches_preset(clean, presets["active"]):
        presets["active"] = "custom"
        presets["custom"] = {key: deepcopy(clean[key]) for key in ("work_time_minutes", "break_time_minutes", "break_time_seconds", "notifications_seconds_before")}
        presets["custom"]["notifications_mode"] = "manual" if isinstance(config.get("notifications_seconds_before"), list) else "auto"
    clean["presets"] = presets
    if presets["active"] == "custom":
        clean["notifications_seconds_before"] = effective_custom_notifications(presets["custom"])
    _migrate_custom_profile(presets, defaults["presets"]["custom"])
    if presets["active"].startswith("user_"):
        apply_preset(clean, presets["active"])

    if not isinstance(clean.get("behavior"), dict):
        clean["behavior"] = deepcopy(defaults["behavior"])
    behavior = deep_merge(defaults["behavior"], clean["behavior"])
    for bool_key in ("auto_close_break_screen", "pass_through_break", "full_pass_through_break", "afk_enabled", "afk_credit_enabled", "system_break_credit_enabled", "protected_apps_enabled", "presentation_mode_enabled", "flow_detection_enabled", "eye_care_enabled"):
        behavior[bool_key] = as_bool(behavior.get(bool_key), defaults["behavior"][bool_key])
    if behavior["system_return_mode"] not in ("adaptive", "continue", "restart"):
        behavior["system_return_mode"] = "adaptive"
    disabled = behavior["protected_apps_disabled"]
    behavior["protected_apps_disabled"] = [value for value in disabled if isinstance(value, str)] if isinstance(disabled, list) else []
    custom = behavior["protected_apps_custom"]
    normalized_custom = []
    custom_positions = {}
    if isinstance(custom, list):
        for entry in custom:
            if not isinstance(entry, dict):
                continue
            enabled = entry.get("enabled", True)
            enabled = enabled if isinstance(enabled, bool) else True
            for key in ("package_family", "exe_path", "exe_name"):
                value = entry.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                value = value.strip()
                if key == "exe_name":
                    # Process-name entries deliberately contain only a basename.
                    value = normalize_exe_name(value)
                    if value is None:
                        continue
                normalized = {key: value}
                if not enabled:
                    normalized["enabled"] = False
                identity = custom_entry_key(normalized)
                if identity is None:
                    continue
                existing_index = custom_positions.get(identity)
                if existing_index is None:
                    custom_positions[identity] = len(normalized_custom)
                    normalized_custom.append(normalized)
                elif not enabled:
                    # Conflicting duplicates resolve safely: one disabled copy
                    # must not be re-enabled by a second record of the same app.
                    normalized_custom[existing_index]["enabled"] = False
    behavior["protected_apps_custom"] = normalized_custom
    behavior["afk_threshold_minutes"] = as_int(behavior.get("afk_threshold_minutes"), defaults["behavior"]["afk_threshold_minutes"], 1, 1440)
    behavior["flow_postpone_seconds"] = as_int(behavior.get("flow_postpone_seconds"), defaults["behavior"]["flow_postpone_seconds"], 1, 3600)
    behavior["flow_max_postpone_total_seconds"] = as_int(behavior.get("flow_max_postpone_total_seconds"), defaults["behavior"]["flow_max_postpone_total_seconds"], 5, 86400)
    clean["behavior"] = behavior

    return clean


class ConfigManager:
    def __init__(self, user_file: Path = USER_CONFIG_FILE, *, read_only: bool = False) -> None:
        self.user_file = user_file
        self.read_only = read_only
        self.new_profile = self._is_clean_new_profile(self.user_file, read_only=read_only)
        self.recovery_path: Path | None = None
        self.recovery_notice = ""

    @staticmethod
    def _is_clean_new_profile(user_file: Path, *, read_only: bool) -> bool:
        """Identify a genuinely empty writable profile before load() creates config."""
        if read_only:
            return False
        user_file = Path(user_file)
        try:
            user_file.lstat()
            return False
        except FileNotFoundError:
            pass
        except OSError:
            return False

        try:
            parent_stat = user_file.parent.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if (not stat.S_ISDIR(parent_stat.st_mode)
                or getattr(parent_stat, "st_file_attributes", 0) & 0x400):
            return False

        try:
            for entry in user_file.parent.iterdir():
                if entry.name != "app.lock":
                    return False
                entry_stat = entry.lstat()
                if (not stat.S_ISREG(entry_stat.st_mode)
                        or getattr(entry_stat, "st_file_attributes", 0) & 0x400):
                    return False
        except OSError:
            return False
        return True

    def load(self) -> dict[str, Any]:
        user_exists = local_file_exists(self.user_file)
        persisted_config = self._read_yaml(self.user_file, backup_invalid=not self.read_only)
        user_config = _with_custom_notification_provenance(persisted_config)
        user_config_corrupt = self.recovery_path is not None
        user_has_onboarding = isinstance(user_config.get("onboarding"), dict)
        user_appearance = user_config.get("appearance") if isinstance(user_config.get("appearance"), dict) else {}
        user_has_theme = "app_theme" in user_appearance
        config = deepcopy(DEFAULT_CONFIG)
        config = deep_merge(config, self._read_yaml(DEFAULT_CONFIG_FILE))
        if not user_exists:
            config["presets"]["reminders"] = {key: [120, 30] for key in PRESETS}
        config = deep_merge(config, user_config)
        if "snooze_minutes" in user_config and "snooze_long_seconds" not in user_config:
            config["snooze_long_seconds"] = as_int(user_config["snooze_minutes"], 5, 1, 120) * 60
        if user_config and "notifications_seconds_before" not in user_config:
            # An inherited factory value is not an explicit user's preference.
            config.pop("notifications_seconds_before", None)
        if user_config and "break_time_seconds" not in user_config:
            old_key = user_config.get("presets", {}).get("active") if isinstance(user_config.get("presets"), dict) else None
            config["break_time_seconds"] = 20 if old_key == "20-20-20" and config["work_time_minutes"] == 20 and config["break_time_minutes"] == 1 else as_int(config["break_time_minutes"], 2, 1, 120) * 60
        config = validate_config(config)
        if user_exists and config["presets"]["active"] in PRESETS:
            # Preserve the selected rhythm's explicit alerts when users switch back to it.
            config["presets"].setdefault("reminders", {})[config["presets"]["active"]] = list(config["notifications_seconds_before"])
        if user_exists and not user_has_theme:
            config["appearance"]["app_theme"] = "dark"
        if user_exists and not user_has_onboarding and not user_config_corrupt:
            # Istniejacy uzytkownik nie powinien ponownie dostac kreatora po
            # aktualizacji aplikacji. Nowy profil bez pliku pozostaje incomplete.
            config["onboarding"]["completed"] = True
        if not self.read_only and config != persisted_config:
            self.save(config)
        return config

    def save(self, config: dict[str, Any]) -> None:
        if self.read_only:
            raise RuntimeError("Profil oczekuje na zatwierdzenie aktualizacji.")
        self.user_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.user_file.with_name(f"{self.user_file.name}.tmp")
        with open(temporary, "w", encoding="utf-8") as f:
            yaml.safe_dump(config, f, sort_keys=False, allow_unicode=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, self.user_file)

    def _read_yaml(self, path: Path, *, backup_invalid: bool = False) -> dict[str, Any]:
        if not local_file_exists(path):
            return {}
        try:
            original = path.read_bytes()
        except OSError as exc:
            if not self.read_only:
                log_error(f"Nie udało się odczytać YAML: {path}", exc)
            raise
        try:
            data = yaml.safe_load(original.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Plik konfiguracji musi zawierać obiekt YAML.")
            return data
        except (UnicodeDecodeError, yaml.YAMLError, ValueError) as exc:
            if self.read_only:
                raise ValueError("Konfiguracja wymaga odzyskania przed aktualizacją.") from exc
            log_error(f"Nie udało się odczytać YAML: {path}", exc)
            if backup_invalid:
                self.recovery_path = preserve_invalid_file(path, original)
                self.recovery_notice = f"Uszkodzony plik konfiguracji zachowano w kopii: {self.recovery_path}"
            return {}
