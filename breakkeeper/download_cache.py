"""Bounded download scratch space; caller owns app.lock and serializes workers.

Only closed, identity-bound receipts authorize exact-file cleanup. Transactions,
recovery copies and unrecognized entries are never cleanup candidates.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

from .app_paths import _reject_reparse_path
from .update_checker import valid_version


MAX_CACHE_BYTES = 750 * 1024 * 1024
MAX_CACHE_ENTRIES = 256  # Includes unknown files and nested directories.
MAX_RECEIPTS = 64
MAX_RECEIPT_BYTES = 2048
MIN_FREE_BYTES = 8 * 1024 * 1024
_SUFFIXES = {".exe", ".msi", ".zip", ".bin"}
_RECEIPT_NAME = re.compile(r"[a-f0-9]{64}\.json\Z")


def _digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _publish_new(source: Path, target: Path) -> None:
    if os.name == "nt":
        os.rename(source, target)  # Windows rename never clobbers an existing target.
    else:
        os.link(source, target)
        source.unlink()  # GENERATED_TEMP_OK: exclusively created same-run metadata/partial.


@dataclass(frozen=True)
class DownloadEntry:
    root: Path
    key: str
    record: dict

    @property
    def receipt(self) -> Path:
        return self.root / f"{self.key}.json"

    @property
    def temporary_receipt(self) -> Path:
        return self.root / f"{self.key}.json.tmp"

    @property
    def partial(self) -> Path:
        return self.root / f"{self.key}.partial"

    @property
    def target(self) -> Path:
        return self.root / (self.key + self.record["suffix"])


class DownloadCache:
    def __init__(self, updates_dir: Path, max_download_bytes: int) -> None:
        self.root = Path(os.path.abspath(updates_dir)) / "downloads"
        self.max_download_bytes = max_download_bytes
        self._created: dict[Path, os.stat_result] = {}

    @staticmethod
    def _same_file(left: os.stat_result, right: os.stat_result) -> bool:
        return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)

    @staticmethod
    def _fingerprint(info: os.stat_result) -> tuple:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    @staticmethod
    def _plain_stat(path: Path) -> os.stat_result | None:
        _reject_reparse_path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Element cache nie jest zwykłym plikiem; zachowano go.")
        return info

    def _verified_payload(self, path: Path, entry: DownloadEntry) -> os.stat_result | None:
        before = self._plain_stat(path)
        if before is None:
            return None
        expected_size = entry.record["size_bytes"] if entry.record["state"] == "complete" else entry.record["expected_size"]
        if (
            not 1 <= before.st_size <= self.max_download_bytes or expected_size not in {0, before.st_size}
            or _digest(path) != entry.record["sha256"]
        ):
            raise ValueError("Plik cache zmienił się; zachowano go bez nadpisywania. Sprawdź folder downloads.")
        after = self._plain_stat(path)
        if after is None or self._fingerprint(before) != self._fingerprint(after):
            raise ValueError("Tożsamość pliku cache zmieniła się podczas sprawdzania; zachowano pliki.")
        return after

    def _directory(self) -> None:
        _reject_reparse_path(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        _reject_reparse_path(self.root)

    @staticmethod
    def _key(record: dict) -> str:
        identity = {key: record[key] for key in ("version", "sha256", "expected_size", "suffix")}
        return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def _usage(self) -> tuple[int, int]:
        """Bounded read-only traversal counts foreign remnants without following links."""
        _reject_reparse_path(self.root)
        total = count = 0
        pending = [self.root]
        while pending:
            directory = pending.pop()
            _reject_reparse_path(directory)
            with os.scandir(directory) as children:
                for child in children:
                    count += 1
                    if count > MAX_CACHE_ENTRIES:
                        raise ValueError("Cache pobierania ma zbyt wiele elementów; zachowano nierozpoznane pliki.")
                    info = child.stat(follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                        raise ValueError("Cache pobierania zawiera dowiązanie lub reparse point; zachowano pliki.")
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(child.path))
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
                    else:
                        raise ValueError("Cache pobierania zawiera nierozpoznany typ elementu.")
        return total, count

    def ensure_capacity(self, extra: int, *, entries: int = 0) -> None:
        used, count = self._usage()
        if used + extra > MAX_CACHE_BYTES or count + entries > MAX_CACHE_ENTRIES:
            raise ValueError("Cache pobierania osiągnął limit; nierozpoznane pliki pozostawiono bez zmian.")

    def _owned(self, path: Path, *, temporary: bool = False) -> DownloadEntry | None:
        name = path.name.removesuffix(".tmp") if temporary else path.name
        if not _RECEIPT_NAME.fullmatch(name):
            return None
        try:
            before = self._plain_stat(path)
        except ValueError:
            return None
        if before is None or before.st_size > MAX_RECEIPT_BYTES:
            return None
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_RECEIPT_BYTES + 1)
            after = self._plain_stat(path)
            if len(raw) > MAX_RECEIPT_BYTES or after is None or self._fingerprint(before) != self._fingerprint(after):
                return None
            record = json.loads(raw)
            if not isinstance(record, dict) or set(record) != {
                "schema", "version", "sha256", "expected_size", "suffix", "state", "size_bytes",
            }:
                return None
            if (
                type(record["schema"]) is not int or record["schema"] != 1
                or not isinstance(record["version"], str) or not valid_version(record["version"])
                or not isinstance(record["sha256"], str) or re.fullmatch(r"[a-f0-9]{64}", record["sha256"]) is None
                or type(record["expected_size"]) is not int or not 0 <= record["expected_size"] <= self.max_download_bytes
                or record["suffix"] not in _SUFFIXES or record["state"] not in {"partial", "complete"}
                or type(record["size_bytes"]) is not int or not 0 <= record["size_bytes"] <= self.max_download_bytes
                or (record["state"] == "partial" and record["size_bytes"] != 0)
                or (record["state"] == "complete" and record["size_bytes"] < 1)
                or (record["state"] == "complete" and record["expected_size"] not in {0, record["size_bytes"]})
            ):
                return None
            key = self._key(record)
            return DownloadEntry(self.root, key, record) if name == key + ".json" else None
        except (ValueError, TypeError, KeyError):
            return None

    def _removal_plan(self, entry: DownloadEntry) -> list[tuple[Path, os.stat_result]]:
        """Preflight the whole group before removing any exact owner file."""
        if self._owned(entry.receipt) != entry:
            raise ValueError("Receipt cache zmienił się; zachowano pliki.")
        plan = []
        verified_target = None
        for path in (entry.partial, entry.target, entry.temporary_receipt, entry.receipt):
            info = self._plain_stat(path)
            if info is None:
                continue
            created = self._created.get(path)
            if created is not None and not self._same_file(created, info):
                raise ValueError("Tożsamość pliku cache zmieniła się; zachowano całą grupę.")
            if path == entry.target:
                info = self._verified_payload(path, entry)
                if info is None:
                    raise ValueError("Plik cache zniknął podczas przygotowania sprzątania.")
                verified_target = info
            elif path == entry.partial and created is None:
                raise ValueError("Zachowano przerwane pobranie bez potwierdzonej tożsamości; ten klucz cache jest zajęty.")
            elif path == entry.temporary_receipt and created is None:
                other = self._owned(path, temporary=True)
                permitted = [entry.record]
                if entry.record["state"] == "partial" and verified_target is not None:
                    permitted.append({**entry.record, "state": "complete", "size_bytes": verified_target.st_size})
                if other is None or other.key != entry.key or other.record not in permitted:
                    raise ValueError("Zachowano nierozpoznany tymczasowy receipt cache.")
                after = self._plain_stat(path)
                if after is None or self._fingerprint(info) != self._fingerprint(after):
                    raise ValueError("Tymczasowy receipt cache zmienił się podczas sprawdzania.")
            elif path == entry.receipt:
                if self._owned(path) != entry:
                    raise ValueError("Receipt cache zmienił zawartość; zachowano pliki.")
                after = self._plain_stat(path)
                if after is None or self._fingerprint(info) != self._fingerprint(after):
                    raise ValueError("Receipt cache zmienił się podczas sprawdzania.")
            plan.append((path, info))
        return plan

    def _apply_removal(self, plan: list[tuple[Path, os.stat_result]]) -> None:
        # Check every planned file again before the first unlink (all-or-none preflight).
        for path, identity in plan:
            current = self._plain_stat(path)
            if current is None or self._fingerprint(current) != self._fingerprint(identity):
                raise ValueError("Plik cache zmienił się przed sprzątaniem; zachowano pliki.")
        for path, identity in plan:
            current = self._plain_stat(path)
            if current is None or self._fingerprint(current) != self._fingerprint(identity):
                raise ValueError("Plik cache zmienił się podczas sprzątania; zatrzymano operację.")
            # GENERATED_TEMP_OK: rejected intermediate files of this download.
            # USER_STATE_RESET_OK: finished/aborted generated staging from the
            # previous serialized worker, bounded by its closed validated receipt.
            # Existing Przerywnik staging ledger owner; never recursive cleanup.
            path.unlink()
            self._created.pop(path, None)

    def _discard_same_run(self, path: Path) -> None:
        # GENERATED_TEMP_OK: only the inode opened exclusively by this run.
        created = self._created.get(path)
        try:
            current = self._plain_stat(path)
            if created is not None and current is not None and self._same_file(created, current):
                path.unlink()
                self._created.pop(path, None)
        except (OSError, ValueError):
            pass

    def _write_receipt(self, entry: DownloadEntry, record: dict) -> None:
        _reject_reparse_path(entry.temporary_receipt)
        _reject_reparse_path(entry.receipt)
        try:
            with entry.temporary_receipt.open("xb") as stream:
                self._created[entry.temporary_receipt] = os.fstat(stream.fileno())
                stream.write(json.dumps(record, sort_keys=True).encode())
                stream.flush()
                os.fsync(stream.fileno())
            current = self._plain_stat(entry.receipt)
            if current is not None and (
                entry.receipt not in self._created or not self._same_file(self._created[entry.receipt], current)
                or self._owned(entry.receipt) != entry
            ):
                raise ValueError("Receipt cache zmienił się przed publikacją; zachowano go.")
            temporary = self._plain_stat(entry.temporary_receipt)
            if temporary is None or not self._same_file(self._created[entry.temporary_receipt], temporary):
                raise ValueError("Tymczasowy receipt cache zmienił tożsamość; zachowano go.")
            staged = self._owned(entry.temporary_receipt, temporary=True)
            if staged is None or staged.record != record:
                raise ValueError("Tymczasowy receipt cache zmienił zawartość; zachowano go.")
            if current is None:
                _publish_new(entry.temporary_receipt, entry.receipt)
            else:
                os.replace(entry.temporary_receipt, entry.receipt)
            self._created[entry.receipt] = self._created.pop(entry.temporary_receipt)
        except BaseException:
            self._discard_same_run(entry.temporary_receipt)
            raise

    def begin(self, version: str, digest: str, size: int, suffix: str, held: set[Path]) -> tuple[DownloadEntry, bool]:
        record = {"schema": 1, "version": version, "sha256": digest, "expected_size": size,
                  "suffix": suffix if suffix in _SUFFIXES else ".bin", "state": "partial", "size_bytes": 0}
        entry = DownloadEntry(self.root, self._key(record), record)
        self._directory()
        self._usage()  # Refuse unknown/reparse trees before any cleanup.
        receipts = []
        for path in self.root.iterdir():
            owned = self._owned(path)
            if owned is not None:
                receipts.append(owned)
        existing = next((owned for owned in receipts if owned.key == entry.key), None)
        ready = False
        plan = []
        if existing is not None:
            # This also recognizes a fully verified payload published just before
            # a crash left its receipt in the partial state. No clobber or refetch.
            ready = self._verified_payload(existing.target, existing) is not None
            if not ready:
                if existing.target in held:
                    raise ValueError("Plik cache używany przez worker zniknął; zachowano receipt.")
                plan.extend(self._removal_plan(existing))
        for owned in receipts:
            if owned.key != entry.key and owned.target not in held:
                try:
                    plan.extend(self._removal_plan(owned))
                except ValueError:
                    pass  # Changed/unknown groups remain intact and count against budget.
        self._apply_removal(plan)
        if ready:
            self.ensure_capacity(0)
            return existing, True
        # Do not overwrite unknown colliding files, even when their names look owned.
        for path in (entry.receipt, entry.temporary_receipt, entry.partial, entry.target):
            _reject_reparse_path(path)
            if path.exists():
                raise ValueError("Nierozpoznany plik zajmuje nazwę cache; zachowano go.")
        if sum(1 for path in self.root.iterdir() if self._owned(path) is not None) >= MAX_RECEIPTS:
            raise ValueError("Cache pobierania osiągnął limit receiptów.")
        reserve = size or self.max_download_bytes
        self.ensure_capacity(reserve + 2 * MAX_RECEIPT_BYTES, entries=4)
        if shutil.disk_usage(self.root).free < reserve + MIN_FREE_BYTES:
            raise ValueError("Za mało wolnego miejsca na bezpieczne pobranie aktualizacji.")
        self._write_receipt(entry, record)
        return entry, False

    def finish(self, entry: DownloadEntry) -> Path:
        _reject_reparse_path(entry.partial)
        _reject_reparse_path(entry.target)
        partial = self._plain_stat(entry.partial)
        if partial is None or entry.partial not in self._created or not self._same_file(self._created[entry.partial], partial):
            raise ValueError("Częściowe pobranie zmieniło tożsamość; zachowano pliki.")
        verified = self._verified_payload(entry.partial, entry)
        if verified is None:
            raise ValueError("Częściowy plik zniknął przed zatwierdzeniem cache.")
        size = verified.st_size
        _publish_new(entry.partial, entry.target)
        self._created[entry.target] = self._created.pop(entry.partial)
        self._write_receipt(entry, {**entry.record, "state": "complete", "size_bytes": size})
        return entry.target

    def open_partial(self, entry: DownloadEntry):
        _reject_reparse_path(entry.partial)
        stream = entry.partial.open("xb")
        self._created[entry.partial] = os.fstat(stream.fileno())
        return stream

    def abort(self, entry: DownloadEntry) -> None:
        current = self._owned(entry.receipt)
        if current is not None and current.key == entry.key:
            try:
                self._apply_removal(self._removal_plan(current))
            except (OSError, ValueError):
                pass  # Never delete a changed/unknown group or hide the original error.
