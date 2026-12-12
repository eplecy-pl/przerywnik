"""Small shared catalog of timer profiles; saved custom times stay authoritative."""
from dataclasses import dataclass
from copy import deepcopy
import unicodedata
import uuid

NOTIFICATION_THRESHOLDS = (1800, 1200, 600, 300, 120, 30)


def automatic_notification_times(work_minutes):
    """Default alerts that can occur strictly within this work interval."""
    return [seconds for seconds in NOTIFICATION_THRESHOLDS if seconds < work_minutes * 60]


def effective_custom_notifications(custom):
    """Filter remembered manual alerts without discarding out-of-range values."""
    work_seconds = custom["work_time_minutes"] * 60
    values = custom.get("notifications_seconds_before")
    if custom.get("notifications_mode", "manual" if isinstance(values, list) else "auto") == "auto":
        return automatic_notification_times(custom["work_time_minutes"])
    result = set()
    for value in values if isinstance(values, (list, tuple)) else ():
        if isinstance(value, bool):
            continue
        try:
            seconds = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 < seconds < work_seconds:
            result.add(seconds)
    return sorted(result, reverse=True)


def update_custom_times(config, work_minutes, break_seconds):
    """Change the custom rhythm while retaining its notification preference."""
    custom = config.setdefault("presets", {}).setdefault("custom", {})
    custom.update(work_time_minutes=work_minutes, break_time_seconds=break_seconds,
                  break_time_minutes=max(1, break_seconds // 60))
    apply_preset(config, "custom")


@dataclass(frozen=True)
class Preset:
    label: str
    description: str
    work_minutes: int
    break_seconds: int
    telemetry: str

    @property
    def notifications_seconds_before(self) -> tuple[int, ...]:
        return tuple(automatic_notification_times(self.work_minutes))

EYE_CARE_DESCRIPTION = "Co 20 minut spójrz przez 20 sekund na obiekt oddalony o 20 stóp (około 6 metrów)."
BHP_POLICY = "Profil oparty na § 7 rozporządzenia o pracy przy monitorach. Ustawia rytm i przypomnienia; pozostałe wybory zachowuje."
BHP_SOURCE = "Źródło: § 7 rozporządzenia o monitorach, Dz.U. 2025 poz. 58: https://eli.gov.pl/eli/DU/2025/58/ogl. Profil nie jest certyfikatem zgodności stanowiska. STOP i drzemka są Twoją decyzją."
PRESETS = {
    "domyslny": Preset("Domyślny (30 min / 2 min)", "Proponowany rytm Przerywnika. Możesz dostosować go do swojego dnia.", 30, 120, "default"),
    "bhp_60_5": Preset("Standardowe polskie BHP (60 min / 5 min)", "Na podstawie § 7 rozporządzenia o pracy przy monitorach (Dz.U. 2025 poz. 58).", 60, 300, "60_5"),
    "szkolny": Preset("Szkolny (45 min / 5 min)", "Rytm 45 minut pracy i 5 minut przerwy.", 45, 300, "custom"),
    "pomodoro": Preset("Pomodoro (25 min / 5 min)", "Technika pracy w skupionych blokach oddzielonych odpoczynkiem.", 25, 300, "25_5"),
    "20-20-20": Preset("Reguła 20-20-20 (20 min / 20 sek)", EYE_CARE_DESCRIPTION, 20, 20, "20_20"),
}
PRESET_LABELS = {key: value.label for key, value in PRESETS.items()} | {"custom": "Własny"}

MAX_USER_PROFILES = 5


class DuplicateProfileName(ValueError):
    def __init__(self, existing_id):
        self.existing_id = existing_id
        super().__init__("Profil o tej nazwie już istnieje. Potwierdź jego aktualizację.")


class ProfileLimitError(ValueError):
    pass


def format_duration(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes} min {seconds} sek" if minutes and seconds else (f"{minutes} min" if minutes else f"{seconds} sek")


def profile_name_key(name):
    """Compare canonical Unicode spellings without changing the displayed name."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


RESERVED_PROFILE_NAME_KEYS = {
    profile_name_key(value) for value in
    (set(PRESET_LABELS) | set(PRESET_LABELS.values())
     | {preset.label.split(" (")[0] for preset in PRESETS.values()})
}


def validate_profile_name(name, *, allow_reserved=False):
    if not isinstance(name, str) or any(unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in name):
        raise ValueError("Nazwa profilu nie może zawierać znaków sterujących ani nowych wierszy.")
    name = name.strip()
    if not name or len(name) > 40:
        raise ValueError("Nazwa profilu musi mieć od 1 do 40 znaków.")
    if not allow_reserved and profile_name_key(name) in RESERVED_PROFILE_NAME_KEYS:
        raise ValueError("Ta nazwa jest zarezerwowana dla profilu wbudowanego.")
    return name


def resolve_profile(config, key):
    if key in PRESETS:
        preset = PRESETS[key]
        return dict(work_time_minutes=preset.work_minutes, break_time_seconds=preset.break_seconds,
                    break_time_minutes=max(1, preset.break_seconds // 60), notifications_mode="auto",
                    notifications_seconds_before=list(preset.notifications_seconds_before))
    if key == "custom":
        return config.get("presets", {}).get("custom", {})
    return next((profile for profile in config.get("presets", {}).get("user_profiles", []) if profile.get("id") == key), None)


def preset_options(config):
    options = dict(PRESET_LABELS)
    presets = config.get("presets")
    profiles = presets.get("user_profiles") if isinstance(presets, dict) else None
    for profile in profiles if isinstance(profiles, list) else []:
        if not isinstance(profile, dict) or not all(field in profile for field in ("id", "name", "work_time_minutes", "break_time_seconds")):
            continue
        if not isinstance(profile["id"], str) or not profile["id"].startswith("user_"):
            continue
        if type(profile["break_time_seconds"]) is not int or type(profile["work_time_minutes"]) is not int:
            continue
        options[profile["id"]] = f'{profile["name"]} ({profile["work_time_minutes"]} min / {format_duration(profile["break_time_seconds"])})'
    return options


def save_user_profile(config, name, work_minutes, break_seconds, notifications_mode=None,
                      notifications_seconds_before=None, *, profile_id=None, overwrite_id=None):
    name = validate_profile_name(name)
    if type(work_minutes) is not int or not 1 <= work_minutes <= 720:
        raise ValueError("Czas pracy musi wynosić od 1 do 720 minut.")
    if type(break_seconds) is not int or not 1 <= break_seconds <= 7200:
        raise ValueError("Czas przerwy musi wynosić od 1 do 7200 sekund.")
    profiles = config.setdefault("presets", {}).setdefault("user_profiles", [])
    target_id = profile_id or overwrite_id
    if target_id in PRESET_LABELS:
        raise ValueError("Nie można zmieniać profilu wbudowanego.")
    target = next((item for item in profiles if item["id"] == target_id), None)
    if target_id and target is None:
        raise ValueError("Nie znaleziono profilu do aktualizacji.")
    duplicate = next((item for item in profiles if profile_name_key(item["name"]) == profile_name_key(name) and item is not target), None)
    if duplicate:
        raise DuplicateProfileName(duplicate["id"])
    if target is None and len(profiles) >= MAX_USER_PROFILES:
        raise ProfileLimitError("Możesz zapisać maksymalnie 5 własnych profili. Usuń lub zaktualizuj istniejący.")
    profile = deepcopy(target or config.get("presets", {}).get("custom", {}))
    profile.update(id=target_id or "user_" + uuid.uuid4().hex, name=name,
                   work_time_minutes=work_minutes, break_time_seconds=break_seconds)
    profile["break_time_minutes"] = max(1, profile["break_time_seconds"] // 60)
    if notifications_mode is not None:
        if notifications_mode not in {"auto", "manual"}:
            raise ValueError("Wybierz automatyczne albo własne przypomnienia.")
        profile["notifications_mode"] = notifications_mode
    profile.setdefault("notifications_mode", "auto")
    if notifications_seconds_before is not None:
        profile["notifications_seconds_before"] = list(notifications_seconds_before)
    profile.setdefault("notifications_seconds_before", [])
    if target is None:
        profiles.append(profile)
    else:
        target.clear()
        target.update(profile)
    if config["presets"].get("active") == profile["id"]:
        apply_preset(config, profile["id"])
    return profile["id"]


def delete_user_profile(config, profile_id):
    if profile_id in PRESET_LABELS:
        raise ValueError("Nie można usunąć profilu wbudowanego.")
    profiles = config.setdefault("presets", {}).setdefault("user_profiles", [])
    for profile in profiles:
        if profile["id"] == profile_id:
            profiles.remove(profile)
            if config["presets"].get("active") == profile_id:
                apply_preset(config, "domyslny")
            return True
    return False

def matches_preset(config, key):
    preset = resolve_profile(config, key)
    return bool(preset and config.get("work_time_minutes") == preset.get("work_time_minutes")
                and config.get("break_time_seconds") == preset.get("break_time_seconds"))

def apply_preset(config, key):
    profile = resolve_profile(config, key)
    if profile is None:
        raise ValueError("Nie znaleziono profilu.")
    config.setdefault("presets", {})["active"] = key
    preset = PRESETS.get(key)
    if preset:
        config.update(work_time_minutes=preset.work_minutes,
                      break_time_minutes=max(1, preset.break_seconds // 60), break_time_seconds=preset.break_seconds)
        overrides = config["presets"].get("reminders")
        times = overrides.get(key) if isinstance(overrides, dict) else None
        config["notifications_seconds_before"] = list(times if isinstance(times, list) else preset.notifications_seconds_before)
    else:
        custom = profile
        for field in ("work_time_minutes", "break_time_minutes", "break_time_seconds"):
            if field in custom:
                value = custom[field]
                config[field] = list(value) if isinstance(value, list) else value
        if "work_time_minutes" in custom:
            config["notifications_seconds_before"] = effective_custom_notifications(custom)

def effective_behavior(config):
    return dict(config.get("behavior", {}))
