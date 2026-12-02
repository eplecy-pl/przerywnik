"""Operator keys: Windows user DPAPI storage and encrypted PKCS8 recovery."""
from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
import getpass
import os
from pathlib import Path
import stat
import warnings
from collections.abc import Sequence

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from breakkeeper.release_signatures import (
    MESSAGE_PREFIX, ReleaseSignatureError, _canonical, _json, _fields, _b64,
    canonical_payload, public_key_id,
)

_APP = Path(__file__).resolve().parents[1]
_REPO = next((p for p in _APP.parents if (p / ".git").exists()), _APP)


def _safe_path(path: Path, *, secret: bool = False) -> Path:
    path = Path(os.path.abspath(path))
    try:
        for component in [*reversed(path.parents), path]:
            try:
                info = component.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError
        if secret and (path.is_relative_to(_REPO) or path.is_relative_to(_APP) or ".runtime" in path.parts):
            raise ValueError
    except (OSError, ValueError):
        raise ReleaseSignatureError("Ścieżka klucza musi być poza repo i runtime, bez dowiązań ani junction.") from None
    return path


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(raw: bytes, *, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise ReleaseSignatureError("Przechowywanie klucza wymaga Windows i konta właściciela.")
    data = ctypes.create_string_buffer(raw)
    source = _Blob(len(raw), ctypes.cast(data, ctypes.POINTER(ctypes.c_ubyte)))
    target = _Blob()
    api = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    func = api.CryptUnprotectData if decrypt else api.CryptProtectData
    func.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    func.restype = wintypes.BOOL
    # UI forbidden, LOCAL_MACHINE deliberately absent: current user only.
    if not func(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ReleaseSignatureError("Nie można otworzyć lub zabezpieczyć klucza w kontekście tego konta Windows.")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        if target.pbData:
            ctypes.memset(target.pbData, 0, target.cbData)
            kernel.LocalFree(target.pbData)
        ctypes.memset(data, 0, len(raw))


def _write_new(path: Path, raw: bytes, *, secret: bool = False) -> None:
    path = _safe_path(path, secret=secret)
    try:
        if os.name == "nt" and secret:
            # Protected DACL grants access only to the owner and SYSTEM, at creation.
            import msvcrt
            advapi = ctypes.WinDLL("advapi32", use_last_error=True)
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            descriptor = ctypes.c_void_p()
            convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
            convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
            convert.restype = wintypes.BOOL
            if not convert("D:P(A;;FA;;;SY)(A;;FA;;;OW)", 1, ctypes.byref(descriptor), None):
                raise OSError
            class SecurityAttributes(ctypes.Structure):
                _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]
            attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
            create = kernel.CreateFileW
            create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SecurityAttributes), wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            create.restype = wintypes.HANDLE
            kernel.LocalFree.argtypes = [ctypes.c_void_p]
            kernel.LocalFree.restype = ctypes.c_void_p
            try:
                handle = create(str(path), 0x40000000, 0, ctypes.byref(attrs), 1, 0x80 | 0x00200000, None)
            finally:
                kernel.LocalFree(descriptor)
            if handle == wintypes.HANDLE(-1).value:
                raise OSError
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
            except Exception:
                kernel.CloseHandle(wintypes.HANDLE(handle))
                raise
        else:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        raise ReleaseSignatureError("Nie zapisano pliku. Wymagany jest istniejący katalog, dostęp i nowa nazwa; pliki nie są nadpisywane.") from None


def _read(path: Path, *, secret: bool = False) -> bytes:
    path = _safe_path(path, secret=secret)
    try:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise OSError
        return raw
    except OSError:
        raise ReleaseSignatureError("Nie można bezpiecznie odczytać pliku klucza.") from None


def _public(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def store_signer(path: Path, key: Ed25519PrivateKey) -> str:
    """Store a new owner-bound key. Production callers must choose an external path."""
    _safe_path(path, secret=True)
    if not isinstance(key, Ed25519PrivateKey):
        raise ReleaseSignatureError("Wymagany jest klucz Ed25519.")
    kid = public_key_id(_public(key))
    private = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    envelope = {"schema": 1, "key_id": kid, "dpapi": base64.b64encode(_dpapi(private)).decode("ascii")}
    _write_new(path, _canonical(envelope) + b"\n", secret=True)
    return kid


def load_signer(path: Path) -> tuple[str, Ed25519PrivateKey]:
    envelope = _json(_read(path, secret=True), 65536)
    _fields(envelope, "schema key_id dpapi")
    if type(envelope["schema"]) is not int or envelope["schema"] != 1:
        raise ReleaseSignatureError("Nieprawidłowy format klucza operatora.")
    try:
        key = serialization.load_der_private_key(_dpapi(_b64(envelope["dpapi"]), decrypt=True), password=None)
        if not isinstance(key, Ed25519PrivateKey) or public_key_id(_public(key)) != envelope["key_id"]:
            raise ValueError
    except (ValueError, TypeError):
        raise ReleaseSignatureError("Nie można potwierdzić klucza operatora dla tego konta Windows.") from None
    return envelope["key_id"], key


def sign_payload(payload: dict, key_paths: Sequence[Path]) -> bytes:
    raw = canonical_payload(payload)
    if not 1 <= len(key_paths) <= 4:
        raise ReleaseSignatureError("Podaj od jednego do czterech różnych kluczy podpisujących.")
    entries, seen = [], set()
    for path in key_paths:
        kid, key = load_signer(path)
        if kid in seen:
            raise ReleaseSignatureError("Klucze podpisujące muszą być różne.")
        seen.add(kid)
        entries.append({"key_id": kid, "signature": base64.b64encode(key.sign(MESSAGE_PREFIX + raw)).decode("ascii")})
    return _canonical({"schema": 1, "payload": base64.b64encode(raw).decode("ascii"), "signatures": entries}) + b"\n"


def export_backup(key_path: Path, destination: Path, password: bytes) -> None:
    _safe_path(destination, secret=True)
    if len(password) < 16:
        raise ReleaseSignatureError("Hasło kopii musi mieć co najmniej 16 bajtów UTF-8.")
    _, key = load_signer(key_path)
    raw = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.BestAvailableEncryption(password))
    _write_new(destination, raw, secret=True)


def import_backup(source: Path, destination: Path, password: bytes) -> str:
    _safe_path(destination, secret=True)
    raw = _read(source, secret=True)
    if not raw.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----"):
        raise ReleaseSignatureError("Import wymaga zaszyfrowanego pliku PKCS8.")
    try:
        key = serialization.load_pem_private_key(raw, password=password)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError
    except (ValueError, TypeError):
        raise ReleaseSignatureError("Nie otwarto kopii PKCS8. Sprawdź hasło i format pliku.") from None
    return store_signer(destination, key)


def _password(prompt: str) -> bytes:
    # getpass's echoing fallback must never collect a key-backup password.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt).encode("utf-8")
        except getpass.GetPassWarning:
            raise ReleaseSignatureError("Otwórz interaktywny terminal z ukrytym wprowadzaniem hasła.") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Klucze podpisu wydania Przerywnika. Prywatne pliki przechowuj poza repo i runtime; nie są nadpisywane.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("generate", "Utwórz nowy klucz chroniony kontem Windows"), ("fingerprint", "Wyświetl publiczny odcisk SHA-256"), ("export-public", "Zapisz publiczny zasób klucza"), ("export-backup", "Zapisz zaszyfrowaną kopię PKCS8"), ("import-backup", "Odtwórz klucz z zaszyfrowanej kopii PKCS8")):
        command = commands.add_parser(name, help=help_text, description=help_text)
        command.add_argument("--key", type=Path, required=True, help="Prywatny plik DPAPI poza repo i runtime")
        if name in {"export-public", "export-backup"}:
            command.add_argument("--output", type=Path, required=True, help="Nowy plik wynikowy w istniejącym katalogu")
        if name == "import-backup":
            command.add_argument("--input", type=Path, required=True, help="Zaszyfrowana kopia PKCS8")
    options = parser.parse_args(argv)
    try:
        if options.command == "generate":
            kid = store_signer(options.key, Ed25519PrivateKey.generate())
        elif options.command == "import-backup":
            password = _password("Hasło kopii PKCS8: ")
            kid = import_backup(options.input, options.key, password)
        else:
            kid, key = load_signer(options.key)
            if options.command == "export-public":
                _write_new(options.output, _canonical({"schema": 1, "keys": [{"key_id": kid, "public_key": base64.b64encode(_public(key)).decode("ascii")} ]}) + b"\n")
            elif options.command == "export-backup":
                password = _password("Nowe hasło kopii PKCS8 (co najmniej 16 bajtów UTF-8): ")
                if password != _password("Powtórz hasło: "):
                    raise ReleaseSignatureError("Hasła różnią się; nie zapisano kopii.")
                export_backup(options.key, options.output, password)
        print("Publiczny odcisk SHA-256:", kid)
        return 0
    except (ReleaseSignatureError, OSError):
        print("Operacja nie powiodła się. Sprawdź konto Windows, hasło, format i ścieżki poza repo/runtime; wybierz nową nazwę pliku.")
        return 1
    except (KeyboardInterrupt, EOFError):
        print("Przerwano operację.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
