"""Moduły aplikacji Przerywnik / BreakKeeper."""

import json
from pathlib import Path
import re
import sys


def _package_version() -> str:
    if not getattr(sys, "frozen", False):
        return "1.3.0"
    path = Path(sys._MEIPASS) / "build_version.json"
    with path.open("rb") as handle:
        raw = handle.read(1025)
    if len(raw) > 1024:
        raise ValueError("Nieprawidłowa wersja pakietu aplikacji.")
    value = json.loads(raw)
    version = value.get("version") if isinstance(value, dict) else None
    if (not isinstance(value, dict) or set(value) != {"schema", "version"}
            or type(value.get("schema")) is not int or value.get("schema") != 1 or not isinstance(version, str) or not re.fullmatch(
        r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", version
    )):
        raise ValueError("Nieprawidłowa wersja pakietu aplikacji.")
    return version


APP_VERSION = _package_version()
