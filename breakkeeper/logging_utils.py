from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import logging
import os
import re
import threading
import traceback
from logging.handlers import RotatingFileHandler
from urllib.parse import urlsplit, urlunsplit

from .app_paths import LOG_FILE


MAX_LOG_BYTES = 1_048_576
LOG_BACKUP_COUNT = 3
MAX_CONTEXT_CHARS = 4_096
MAX_DETAILS_CHARS = 65_536
_LOG_LOCK = threading.Lock()
_PROFILE_LOGGING_DISABLED = ContextVar("profile_logging_disabled", default=False)
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_SENSITIVE_ENV_PATHS = ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "TEMP", "TMP")


def redact_log_details(value: object) -> str:
    text = str(value)
    roots = []
    for name in _SENSITIVE_ENV_PATHS:
        root = os.environ.get(name, "").strip().rstrip("\\/")
        if root:
            roots.append((root, f"%{name}%"))
    for root, replacement in sorted(roots, key=lambda item: len(item[0]), reverse=True):
        text = re.sub(re.escape(root), replacement, text, flags=re.IGNORECASE)

    def redact_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ""
        while raw and raw[-1] in ".,;:)]:":
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        try:
            parsed = urlsplit(raw)
            if not parsed.query and not parsed.fragment:
                return raw + trailing
            safe = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "[redacted]" if parsed.query else "", ""))
            return safe + trailing
        except ValueError:
            return "[redacted-url]" + trailing

    return _URL_RE.sub(redact_url, text)


def _bounded(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + "\n[truncated]"


def log_error(context: str, error: BaseException | str) -> None:
    """Diagnostics must never interrupt the operation or recovery being logged."""
    if _PROFILE_LOGGING_DISABLED.get():
        return
    try:
        _write_error_record(context, error)
    except Exception:
        # The data volume may be unavailable too. Do not write to another profile
        # or expose an unredacted fallback while handling an existing failure.
        pass


@contextmanager
def read_only_profile_logging():
    """Pre-COMMIT construction must not create a profile log on a read error."""
    token = _PROFILE_LOGGING_DISABLED.set(True)
    try:
        yield
    finally:
        _PROFILE_LOGGING_DISABLED.reset(token)


def _write_error_record(context: str, error: BaseException | str) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(error, BaseException):
        details = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    else:
        details = str(error)
    safe_context = _bounded(redact_log_details(context), MAX_CONTEXT_CHARS)
    safe_details = _bounded(redact_log_details(details), MAX_DETAILS_CHARS)
    record = logging.LogRecord(
        name="breakkeeper",
        level=logging.ERROR,
        pathname="",
        lineno=0,
        msg=f"{safe_context}\n{safe_details}",
        args=(),
        exc_info=None,
    )
    with _LOG_LOCK:
        handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=MAX_LOG_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
            delay=True,
        )
        try:
            handler.setFormatter(logging.Formatter("\n[%(asctime)s] %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"))
            handler.emit(record)
        finally:
            handler.close()
