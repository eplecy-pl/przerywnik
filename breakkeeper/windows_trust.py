"""Fail-closed native Authenticode verification for downloaded Windows EXEs.

The caller owns the publisher allowlist. Populate it only from the real signer
identity accepted during release signing; product version-resource strings are
not evidence of the certificate publisher. An empty allowlist always fails.
"""

from __future__ import annotations

import ctypes
import hashlib
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from ctypes import wintypes


ERROR_INVALID_HANDLE = ctypes.c_void_p(-1).value
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000
FILE_SHARE_READ = 0x00000001
GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
FILE_TYPE_DISK = 1
FILE_BEGIN = 0
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004

WTD_UI_NONE = 2
WTD_REVOKE_WHOLECHAIN = 1
WTD_CHOICE_FILE = 1
WTD_STATEACTION_VERIFY = 1
WTD_STATEACTION_CLOSE = 2
CERT_NAME_SIMPLE_DISPLAY_TYPE = 4

class InstallerTrustError(RuntimeError):
    """The installer signature, signer identity, or local trust check failed."""


@dataclass(frozen=True)
class VerifiedInstaller:
    publisher: str
    sha256: str
    size_bytes: int
    product_version: str | None = None


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]


class _WINTRUST_FILE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wintypes.DWORD),
        ("pcwszFilePath", wintypes.LPCWSTR),
        ("hFile", wintypes.HANDLE),
        ("pgKnownSubject", ctypes.POINTER(_GUID)),
    ]


class _WINTRUST_DATA(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wintypes.DWORD),
        ("pPolicyCallbackData", ctypes.c_void_p),
        ("pSIPClientData", ctypes.c_void_p),
        ("dwUIChoice", wintypes.DWORD),
        ("fdwRevocationChecks", wintypes.DWORD),
        ("dwUnionChoice", wintypes.DWORD),
        ("pInfoStruct", ctypes.c_void_p),
        ("dwStateAction", wintypes.DWORD),
        ("hWVTStateData", wintypes.HANDLE),
        ("pwszURLReference", wintypes.LPWSTR),
        ("dwProvFlags", wintypes.DWORD),
        ("dwUIContext", wintypes.DWORD),
        ("pSignatureSettings", ctypes.c_void_p),
    ]


class _CRYPT_PROVIDER_CERT_PREFIX(ctypes.Structure):
    # Only the stable leading fields are read. The certificate remains owned
    # by WinTrust state and is queried before that state is closed.
    _fields_ = [("cbStruct", wintypes.DWORD), ("pCert", ctypes.c_void_p)]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", _FILETIME),
        ("ftLastAccessTime", _FILETIME),
        ("ftLastWriteTime", _FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]


@dataclass(frozen=True)
class _TrustApis:
    _libraries: tuple[Any, ...]
    win_verify_trust: Callable[..., int]
    provider_data_from_state: Callable[..., Any]
    provider_signer_from_chain: Callable[..., Any]
    provider_cert_from_chain: Callable[..., Any]
    cert_get_name_string: Callable[..., int]


def _generic_verify_action() -> _GUID:
    return _GUID(
        0x00AAC56B,
        0xCD44,
        0x11D0,
        (wintypes.BYTE * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
    )


def _load_trust_apis() -> _TrustApis:
    try:
        wintrust = ctypes.WinDLL("wintrust", use_last_error=True)
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        win_verify_trust = wintrust.WinVerifyTrust
        provider_data = wintrust.WTHelperProvDataFromStateData
        provider_signer = wintrust.WTHelperGetProvSignerFromChain
        provider_cert = wintrust.WTHelperGetProvCertFromChain
        cert_get_name = crypt32.CertGetNameStringW
    except (AttributeError, OSError) as exc:
        raise InstallerTrustError("Windows trust APIs are unavailable.") from exc

    win_verify_trust.argtypes = [wintypes.HWND, ctypes.POINTER(_GUID), ctypes.POINTER(_WINTRUST_DATA)]
    win_verify_trust.restype = wintypes.LONG
    provider_data.argtypes = [wintypes.HANDLE]
    provider_data.restype = ctypes.c_void_p
    provider_signer.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    provider_signer.restype = ctypes.c_void_p
    provider_cert.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    provider_cert.restype = ctypes.c_void_p
    cert_get_name.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    cert_get_name.restype = wintypes.DWORD
    return _TrustApis(
        (wintrust, crypt32),
        win_verify_trust,
        provider_data,
        provider_signer,
        provider_cert,
        cert_get_name,
    )


def _load_kernel32() -> Any:
    try:
        return ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError) as exc:
        raise InstallerTrustError("Windows file APIs are unavailable.") from exc


def _open_readonly_file(path: Path) -> int:
    kernel32 = _load_kernel32()
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateFileW(
        str(path),
        GENERIC_READ,
        FILE_SHARE_READ,
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL | FILE_FLAG_SEQUENTIAL_SCAN,
        None,
    )
    handle_value = handle if isinstance(handle, int) else getattr(handle, "value", None)
    if handle_value is None or handle_value == ERROR_INVALID_HANDLE:
        error = ctypes.get_last_error()
        raise InstallerTrustError(f"Cannot open installer for read-only verification (Windows error {error}).")

    kernel32.GetFileType.argtypes = [wintypes.HANDLE]
    kernel32.GetFileType.restype = wintypes.DWORD
    if kernel32.GetFileType(handle_value) != FILE_TYPE_DISK:
        kernel32.CloseHandle(handle_value)
        raise InstallerTrustError("Installer path is not a regular disk file.")
    return int(handle_value)


def _close_readonly_file(handle: int) -> None:
    kernel32 = _load_kernel32()
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    if not kernel32.CloseHandle(handle):
        error = ctypes.get_last_error()
        raise InstallerTrustError(f"Could not close the installer verification handle (Windows error {error}).")


def _set_file_pointer(handle: int, offset: int) -> None:
    kernel32 = _load_kernel32()
    kernel32.SetFilePointerEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_longlong,
        ctypes.POINTER(ctypes.c_longlong),
        wintypes.DWORD,
    ]
    kernel32.SetFilePointerEx.restype = wintypes.BOOL
    new_position = ctypes.c_longlong()
    if not kernel32.SetFilePointerEx(handle, offset, ctypes.byref(new_position), FILE_BEGIN):
        error = ctypes.get_last_error()
        raise InstallerTrustError(f"Could not seek the installer verification handle (Windows error {error}).")


def _hash_file_handle(handle: int) -> tuple[str, int]:
    kernel32 = _load_kernel32()
    kernel32.GetFileSizeEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_longlong)]
    kernel32.GetFileSizeEx.restype = wintypes.BOOL
    file_size = ctypes.c_longlong()
    if not kernel32.GetFileSizeEx(handle, ctypes.byref(file_size)) or file_size.value < 0:
        error = ctypes.get_last_error()
        raise InstallerTrustError(f"Could not read installer size (Windows error {error}).")

    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    _set_file_pointer(handle, 0)
    digest = hashlib.sha256()
    total = 0
    buffer = ctypes.create_string_buffer(1024 * 1024)
    while True:
        read_count = wintypes.DWORD()
        if not kernel32.ReadFile(handle, buffer, len(buffer), ctypes.byref(read_count), None):
            error = ctypes.get_last_error()
            raise InstallerTrustError(f"Could not read installer bytes (Windows error {error}).")
        if not read_count.value:
            break
        digest.update(buffer.raw[: read_count.value])
        total += read_count.value

    if total != file_size.value:
        raise InstallerTrustError("Installer size changed during verification.")
    return digest.hexdigest(), total


def _file_identity(handle: int) -> tuple[int, ...]:
    """Return stable identity/metadata while the protected handle is open."""
    kernel32 = _load_kernel32()
    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION),
    ]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    info = _BY_HANDLE_FILE_INFORMATION()
    if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        error = ctypes.get_last_error()
        raise InstallerTrustError(f"Could not confirm installer file identity (Windows error {error}).")
    return (
        int(info.dwVolumeSerialNumber),
        int(info.nFileIndexHigh),
        int(info.nFileIndexLow),
        int(info.nFileSizeHigh),
        int(info.nFileSizeLow),
        int(info.ftLastWriteTime.dwHighDateTime),
        int(info.ftLastWriteTime.dwLowDateTime),
    )


def _product_string_from_path(path: Path, field: str) -> str:
    """Read one bounded PE StringFileInfo field using Windows version.dll."""
    try:
        version_dll = ctypes.WinDLL("version", use_last_error=True)
        size_fn = version_dll.GetFileVersionInfoSizeW
        read_fn = version_dll.GetFileVersionInfoW
        query_fn = version_dll.VerQueryValueW
    except (AttributeError, OSError) as exc:
        raise InstallerTrustError("Windows version-resource APIs are unavailable.") from exc

    size_fn.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    size_fn.restype = wintypes.DWORD
    read_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    read_fn.restype = wintypes.BOOL
    query_fn.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    query_fn.restype = wintypes.BOOL

    ignored = wintypes.DWORD()
    resource_size = int(size_fn(str(path), ctypes.byref(ignored)))
    if resource_size <= 0 or resource_size > 16 * 1024 * 1024:
        raise InstallerTrustError("Installer has no usable PE version resource.")
    resource = ctypes.create_string_buffer(resource_size)
    if not read_fn(str(path), 0, resource_size, ctypes.cast(resource, ctypes.c_void_p)):
        raise InstallerTrustError("Windows could not read the installer PE version resource.")

    translations_pointer = ctypes.c_void_p()
    translations_length = wintypes.UINT()
    if not query_fn(
        ctypes.cast(resource, ctypes.c_void_p),
        "\\VarFileInfo\\Translation",
        ctypes.byref(translations_pointer),
        ctypes.byref(translations_length),
    ) or not translations_pointer.value or translations_length.value < 4:
        raise InstallerTrustError(f"Installer PE resource has no {field} translation table.")

    if translations_length.value > resource_size:
        raise InstallerTrustError("Installer PE resource has a malformed translation table.")

    raw = ctypes.string_at(translations_pointer, translations_length.value)
    if len(raw) % 4:
        raise InstallerTrustError("Installer PE resource has a malformed translation table.")
    values: set[str] = set()
    for offset in range(0, len(raw), 4):
        language, code_page = int.from_bytes(raw[offset:offset + 2], "little"), int.from_bytes(raw[offset + 2:offset + 4], "little")
        key = f"\\StringFileInfo\\{language:04X}{code_page:04X}\\{field}"
        value_pointer = ctypes.c_void_p()
        value_length = wintypes.UINT()
        if not query_fn(
            ctypes.cast(resource, ctypes.c_void_p),
            key,
            ctypes.byref(value_pointer),
            ctypes.byref(value_length),
        ) or not value_pointer.value or value_length.value == 0:
            if field == "ProductName":
                raise InstallerTrustError("Installer PE resource is missing a ProductName string.")
            continue
        if value_length.value > resource_size // ctypes.sizeof(ctypes.c_wchar):
            raise InstallerTrustError(f"Installer PE resource has a malformed {field} string.")
        value = ctypes.wstring_at(value_pointer.value, value_length.value).rstrip("\0")
        if field == "ProductName":
            if not value or len(value) > 256 or any(ord(character) < 32 for character in value):
                raise InstallerTrustError("Installer PE resource has an invalid ProductName string.")
            # Inno's fixed-width resource slots are right-padded with ASCII
            # spaces. Preserve exact spelling and all other whitespace.
            value = value.rstrip(" ")
            if not value:
                raise InstallerTrustError("Installer PE resource has an empty ProductName string.")
        else:
            value = value.strip()
        if value:
            values.add(value)
    if len(values) != 1:
        raise InstallerTrustError(f"Installer PE resource is missing or has ambiguous {field} strings.")
    return values.pop()


def _product_version_from_path(path: Path) -> str:
    return _product_string_from_path(path, "ProductVersion")


def _product_name_from_path(path: Path) -> str:
    return _product_string_from_path(path, "ProductName")


_SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9A-Za-z-][0-9A-Za-z-]*))*))?$"
)


def _normalize_product_version(value: str) -> str:
    """Validate and trim SemVer while preserving prerelease identity exactly."""
    normalized = value.strip()
    if not _SEMVER_RE.fullmatch(normalized):
        raise InstallerTrustError("Installer ProductVersion is not a supported SemVer string.")
    return normalized


def _publisher_from_state(apis: _TrustApis, state_handle: int) -> str:
    provider_data = apis.provider_data_from_state(state_handle)
    if not provider_data:
        raise InstallerTrustError("Windows could not provide the Authenticode signer chain.")
    signer = apis.provider_signer_from_chain(provider_data, 0, False, 0)
    if not signer:
        raise InstallerTrustError("Installer has no Authenticode signer.")
    provider_cert = apis.provider_cert_from_chain(signer, 0)
    if not provider_cert:
        raise InstallerTrustError("Windows could not provide the Authenticode signer certificate.")
    cert = ctypes.cast(ctypes.c_void_p(provider_cert), ctypes.POINTER(_CRYPT_PROVIDER_CERT_PREFIX)).contents
    if not cert.pCert:
        raise InstallerTrustError("Installer signer certificate is missing.")

    cert_context = cert.pCert
    name_size = apis.cert_get_name_string(
        cert_context,
        CERT_NAME_SIMPLE_DISPLAY_TYPE,
        0,
        None,
        None,
        0,
    )
    if name_size <= 1:
        raise InstallerTrustError("Windows could not read the Authenticode publisher name.")
    publisher_buffer = ctypes.create_unicode_buffer(name_size)
    written = apis.cert_get_name_string(
        cert_context,
        CERT_NAME_SIMPLE_DISPLAY_TYPE,
        0,
        None,
        publisher_buffer,
        name_size,
    )
    publisher = publisher_buffer.value.strip()
    if written <= 1 or not publisher:
        raise InstallerTrustError("Windows returned an empty Authenticode publisher name.")
    return publisher


def _verify_authenticode(path: Path, file_handle: int) -> str:
    apis = _load_trust_apis()
    _set_file_pointer(file_handle, 0)
    file_info = _WINTRUST_FILE_INFO(
        ctypes.sizeof(_WINTRUST_FILE_INFO),
        str(path),
        file_handle,
        None,
    )
    data = _WINTRUST_DATA()
    data.cbStruct = ctypes.sizeof(_WINTRUST_DATA)
    data.dwUIChoice = WTD_UI_NONE
    data.fdwRevocationChecks = WTD_REVOKE_WHOLECHAIN
    data.dwUnionChoice = WTD_CHOICE_FILE
    data.pInfoStruct = ctypes.cast(ctypes.pointer(file_info), ctypes.c_void_p)
    data.dwProvFlags = 0  # Keep normal online revocation retrieval enabled.
    action = _generic_verify_action()
    verification_started = False
    failure: Exception | None = None
    publisher = ""
    try:
        data.dwStateAction = WTD_STATEACTION_VERIFY
        verification_started = True
        status = int(apis.win_verify_trust(None, ctypes.byref(action), ctypes.byref(data)))
        if status != 0:
            raise InstallerTrustError(f"Windows did not trust the Authenticode signature (status 0x{status & 0xFFFFFFFF:08X}).")
        if not data.hWVTStateData:
            raise InstallerTrustError("Windows verified the file but returned no signer state.")
        publisher = _publisher_from_state(apis, data.hWVTStateData)
    except Exception as exc:
        failure = exc
    finally:
        if verification_started:
            data.dwStateAction = WTD_STATEACTION_CLOSE
            try:
                close_status = int(apis.win_verify_trust(None, ctypes.byref(action), ctypes.byref(data)))
                if close_status != 0 and failure is None:
                    failure = InstallerTrustError(
                        f"Windows could not close the Authenticode state (status 0x{close_status & 0xFFFFFFFF:08X})."
                    )
            except Exception as exc:
                if failure is None:
                    failure = InstallerTrustError("Windows could not close the Authenticode state.")
                    failure.__cause__ = exc
    if failure is not None:
        raise failure
    return publisher


def _normalized_publisher(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def verify_installer(
    path: Path,
    expected_publishers: tuple[str, ...],
    *,
    expected_version: str | None = None,
    expected_product_name: str | None = None,
) -> VerifiedInstaller:
    """Verify signature, approved certificate publisher, file digest and PE version.

    `expected_publishers` must contain the exact simple display name returned
    by the verified signing certificate. Keep the release policy empty until
    R6 has produced and independently inspected the real signed publisher.
    ProductVersion is the textual PE resource (Inno's ProductTextVersion,
    defaulting to AppVersion), so beta prerelease suffixes remain part of the
    exact comparison. Numeric file/product version fields cannot distinguish
    beta builds and are deliberately not used as a fallback.
    When requested, ProductName must match exactly in every PE translation.
    Both resource reads occur while the same file verification pin is held.
    """
    if not isinstance(expected_publishers, tuple):
        raise TypeError("expected_publishers must be a tuple of approved signer names.")
    if not expected_publishers or any(not isinstance(value, str) or not value.strip() for value in expected_publishers):
        raise InstallerTrustError("No approved Authenticode publishers are configured.")
    if expected_version is not None:
        expected_version = _normalize_product_version(expected_version)
    if expected_product_name is not None and (
        not isinstance(expected_product_name, str)
        or not expected_product_name
        or expected_product_name != expected_product_name.strip()
        or len(expected_product_name) > 256
        or any(ord(character) < 32 for character in expected_product_name)
    ):
        raise InstallerTrustError("No valid expected ProductName is configured.")
    if sys.platform != "win32":
        raise InstallerTrustError("Native Authenticode verification is supported only on Windows.")

    resolved = path.expanduser().resolve(strict=True)
    if resolved.suffix.casefold() != ".exe":
        raise InstallerTrustError("The update file is not a Windows executable installer.")
    handle = _open_readonly_file(resolved)
    try:
        sha256, size_bytes = _hash_file_handle(handle)
        identity_before = _file_identity(handle)
        product_version = _product_version_from_path(resolved)
        product_name = _product_name_from_path(resolved) if expected_product_name is not None else None
        identity_after = _file_identity(handle)
        if identity_before != identity_after:
            raise InstallerTrustError("Installer file identity changed while reading its version resource.")
        product_version = _normalize_product_version(product_version)
        if expected_version is not None and product_version != expected_version:
            raise InstallerTrustError("Installer ProductVersion does not match the requested release version.")
        if expected_product_name is not None and product_name != expected_product_name:
            raise InstallerTrustError("Installer ProductName does not match the requested product.")
        publisher = _verify_authenticode(resolved, handle)
        approved = {_normalized_publisher(value) for value in expected_publishers}
        if _normalized_publisher(publisher) not in approved:
            raise InstallerTrustError("Installer signer is not in the approved publisher policy.")
        result = VerifiedInstaller(
            publisher=publisher,
            sha256=sha256,
            size_bytes=size_bytes,
            product_version=product_version,
        )
    except BaseException:
        try:
            _close_readonly_file(handle)
        except Exception:
            pass
        raise
    _close_readonly_file(handle)
    return result
