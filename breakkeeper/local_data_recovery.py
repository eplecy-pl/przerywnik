from __future__ import annotations

import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator


class DataRecoveryError(OSError):
    """Raised when corrupt local data cannot be preserved safely."""


def local_file_exists(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


@contextmanager
def atomic_new_file(path: Path) -> Iterator[BinaryIO]:
    """Publish complete bytes without ever replacing another file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}-", suffix=".tmp", delete=False
        ) as stream:
            temporary = Path(stream.name)
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            # Windows rename refuses an existing target, including a racing writer.
            os.rename(temporary, path)
        else:
            # POSIX rename replaces targets; exclusive linking preserves the contract.
            os.link(temporary, path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # An owned temporary file must not mask the original failure or
                # make a completed publication look unsuccessful.
                pass


def copy_local_file_new(source: Path, destination: Path) -> None:
    with source.open("rb") as incoming, atomic_new_file(destination) as outgoing:
        shutil.copyfileobj(incoming, outgoing)


def _recovery_candidates(path: Path) -> Iterator[Path]:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for index in range(1000):
        suffix = f"-{index}" if index else ""
        yield path.with_name(f"{path.name}.corrupt-{stamp}-{os.getpid()}{suffix}.bak")


def preserve_invalid_file(path: Path, original: bytes) -> Path:
    """Save exact source bytes to a new, exclusive local recovery copy."""
    for candidate in _recovery_candidates(path):
        try:
            descriptor = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        except OSError as exc:
            raise DataRecoveryError(f"Nie udało się zachować pliku {path}.") from exc

        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(original)
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            raise DataRecoveryError(f"Nie udało się zachować pliku {path}.") from exc
        return candidate

    raise DataRecoveryError(f"Nie znaleziono wolnej nazwy kopii dla {path}.")
